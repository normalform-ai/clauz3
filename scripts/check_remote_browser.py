"""Real-browser check of remote control and the approval UI at phone width.

Starts the deterministic workspace fixture from check_workspace_browser.py,
turns remote control on from the desktop page, signs a phone-sized browser in
through the QR's share URL, and checks the phone layout of the workspace, a
pending approval card, the Approvals page and the Remote control sheet for
horizontal overflow. Needs a private LAN address and Playwright's Chromium:

    uv run --with playwright python scripts/check_remote_browser.py

Screenshots go to /tmp/clauz3-remote-*.png. They contain a QR code for a
throwaway fixture server that is stopped when the check ends.
"""

import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
EMAIL = ROOT / "examples/email"
IPHONE = {
    "viewport": {"width": 390, "height": 844},
    "device_scale_factor": 3,
    "is_mobile": True,
    "has_touch": True,
    "user_agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15"
        " (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
    ),
}
NO_OVERFLOW = "document.documentElement.scrollWidth <= innerWidth"


def main() -> None:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import expect, sync_playwright

    with tempfile.TemporaryDirectory(prefix="clauz3-remote-") as directory:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        process = subprocess.Popen(
            [
                # The project's own environment, as check_workspace_browser.py
                # does: the fixture's proofs need its exact library versions.
                str(ROOT / ".venv/bin/python"),
                str(ROOT / "scripts/check_workspace_browser.py"),
                "--serve",
                str(port),
                directory,
            ]
        )
        local = f"http://127.0.0.1:{port}"
        try:
            for _ in range(150):
                try:
                    urlopen(local + "/health", timeout=0.2).close()
                    break
                except (URLError, OSError):
                    time.sleep(0.1)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                desk = browser.new_page(viewport={"width": 1380, "height": 1000})
                desk.goto(local + "/ui/login?key=fixture-decide")
                expect(desk.locator("#send")).to_be_enabled(timeout=20000)
                expect(desk.locator("#remote-state")).to_have_text("Off")
                desk.locator("#remote-toggle").click()
                expect(desk.locator("#remote-action")).to_have_text(
                    "Start remote control"
                )
                desk.locator("#remote-sheet").screenshot(
                    path="/tmp/clauz3-remote-sheet-off.png"
                )
                desk.locator("#remote-action").click()
                expect(desk.locator("#remote-qr")).to_be_visible()
                expect(desk.locator("#remote-state")).to_have_text("On")
                desk.locator("#remote-sheet").screenshot(
                    path="/tmp/clauz3-remote-sheet-on.png"
                )
                share = desk.evaluate(
                    "fetch('/api/remote').then(r => r.json()).then(s => s.share_url)"
                )
                desk.locator("#remote-close").click()
                # A pending approval for the phone to decide.
                desk.locator("#prompt").fill(
                    "run:" + str(EMAIL / "cases/only_bob_pass.py")
                )
                desk.locator("#send").click()
                expect(
                    desk.get_by_role("button", name="Approve", exact=True)
                ).to_be_visible(timeout=90000)

                phone_context = browser.new_context(**IPHONE)
                phone = phone_context.new_page()
                errors: list[str] = []
                phone.on("pageerror", lambda error: errors.append(str(error)))
                phone.goto(share)
                phone.wait_for_url("**/ui", timeout=10000)
                assert "#" not in phone.url and "key=" not in phone.url, phone.url
                # The desktop tab holds the conversation; take it over here.
                take_over = phone.locator("#take-over")
                expect(take_over).to_be_visible(timeout=10000)
                take_over.click()
                approve = phone.get_by_role("button", name="Approve", exact=True)
                expect(approve).to_be_visible(timeout=20000)
                phone.screenshot(path="/tmp/clauz3-remote-phone-workspace.png")
                assert phone.evaluate(NO_OVERFLOW), "workspace overflows"
                phone.locator(".request-card").first.scroll_into_view_if_needed()
                phone.screenshot(path="/tmp/clauz3-remote-phone-approval.png")
                assert phone.evaluate(NO_OVERFLOW), "approval card overflows"
                phone.locator("#remote-toggle").click()
                expect(phone.locator("#remote-managed")).to_be_visible()
                expect(phone.locator("#remote-qr")).to_be_hidden()
                phone.screenshot(path="/tmp/clauz3-remote-phone-sheet.png")
                assert phone.evaluate(NO_OVERFLOW), "sheet overflows"
                phone.locator("#remote-close").click()
                approve.click()
                expect(phone.locator(".request-card").first).to_contain_text(
                    "Approved", timeout=20000
                )
                phone.locator('.sidebar nav a[href="/ui/profile"]').click()
                expect(phone.locator("#profile-search")).to_be_visible()
                phone.screenshot(
                    path="/tmp/clauz3-remote-phone-approvals.png", full_page=True
                )
                assert phone.evaluate(NO_OVERFLOW), "Approvals page overflows"

                # Stopping signs the phone out; the desktop stays signed in.
                desk.locator("#remote-toggle").click()
                desk.locator("#remote-action").click()
                expect(desk.locator("#remote-state")).to_have_text("Off")
                # The LAN listener is gone: the phone cannot even connect.
                try:
                    phone.goto(phone.url)
                except PlaywrightError as exc:
                    assert "ERR_CONNECTION_REFUSED" in str(exc), exc
                else:
                    raise AssertionError("the LAN listener survived Stop")
                assert desk.evaluate("fetch('/api/remote').then(r => r.status)") == 200
                # Starting again rotates the credential: the old phone session
                # is signed out and told to scan the new code.
                desk.locator("#remote-action").click()
                expect(desk.locator("#remote-state")).to_have_text("On")
                # A fresh tab with the same cookies: the old one is on
                # Chromium's connection-refused page.
                phone = phone_context.new_page()
                phone.goto(share.split("#")[0] + "ui")
                expect(phone.locator("#remote-sign-in")).to_be_visible()
                phone.screenshot(path="/tmp/clauz3-remote-phone-signed-out.png")
                assert phone.evaluate(NO_OVERFLOW), "sign-in page overflows"
                assert not errors, errors
                browser.close()
        finally:
            process.terminate()
            process.wait(10)
    print("Remote control browser checks passed; screenshots: /tmp/clauz3-remote-*.png")


if __name__ == "__main__":
    main()
