"""Real-browser check of the Remote control sheet's availability, on this network.

Starts the workspace fixture from check_workspace_browser.py with remote
control wired to this computer's real network and real ``tailscale`` CLI, and
opens the sheet at desktop and iPhone widths. Whatever the network, the sheet
must agree with ``/api/remote``: Start greyed out with the reason when no
private LAN address is usable, the help open, and Tailscale offered with the
real MagicDNS name when it is logged in. With ``--tailscale`` (and Tailscale
logged in, with Serve and HTTPS enabled for the tailnet) it also starts
remote control through Tailscale, signs a phone-sized browser in through the
https ts.net share URL, stops it, and checks the serve entry is gone:

    uv run --with playwright python scripts/check_remote_availability_browser.py
    uv run --with playwright python scripts/check_remote_availability_browser.py \\
        --tailscale

Screenshots go to /tmp/clauz3-availability-*.png.
"""

import argparse
import json
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from check_remote_browser import IPHONE, NO_OVERFLOW

from clauz3.approvals.tailscale import Tailscale

ROOT = Path(__file__).resolve().parents[1]


def main(through_tailscale: bool) -> None:
    from playwright.sync_api import expect, sync_playwright

    with tempfile.TemporaryDirectory(prefix="clauz3-availability-") as directory:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        process = subprocess.Popen(
            [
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
                errors: list[str] = []
                pages = {
                    "desktop": browser.new_page(
                        viewport={"width": 1380, "height": 1000}
                    ),
                    "iphone": browser.new_context(**IPHONE).new_page(),
                }
                for name, page in pages.items():
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(local + "/ui/login?key=fixture-decide")
                    expect(page.locator("#remote-toggle")).to_be_visible(timeout=20000)
                    snapshot = page.evaluate(
                        "fetch('/api/remote').then(r => r.json())"
                    )
                    lan = snapshot["availability"]["lan"]
                    tailscale = snapshot["availability"]["tailscale"]
                    print(f"{name}: lan={lan} tailscale={tailscale}")
                    page.locator("#remote-toggle").click()
                    sheet = page.locator("#remote-sheet")
                    expect(sheet).to_be_visible()
                    action = page.locator("#remote-action")
                    if lan["ok"]:
                        expect(action).to_be_enabled()
                        expect(page.locator("#remote-unavailable")).to_be_hidden()
                    else:
                        expect(action).to_be_disabled()
                        expect(page.locator("#remote-unavailable")).to_have_text(
                            lan["reason"]
                        )
                        expect(page.locator("#remote-help")).to_have_attribute(
                            "open", ""
                        )
                    if tailscale["ok"]:
                        expect(page.locator("#remote-tailscale")).to_be_visible()
                        expect(page.locator("#remote-commands")).to_contain_text(
                            f"--allowed-host {tailscale['name']}"
                        )
                    else:
                        expect(page.locator("#remote-tailscale")).to_be_hidden()
                    page.locator("#remote-help").evaluate("d => (d.open = true)")
                    sheet.screenshot(path=f"/tmp/clauz3-availability-{name}.png")
                    assert page.evaluate(NO_OVERFLOW), f"{name} sheet overflows"
                    sheet.evaluate("d => (d.scrollTop = d.scrollHeight)")
                    sheet.screenshot(path=f"/tmp/clauz3-availability-{name}-end.png")
                if through_tailscale:
                    desk = pages["desktop"]
                    assert Tailscale().status().ok, "Tailscale is not logged in"
                    desk.locator("#remote-tailscale").click()
                    expect(desk.locator("#remote-qr")).to_be_visible(timeout=20000)
                    desk.locator("#remote-sheet").screenshot(
                        path="/tmp/clauz3-availability-tailscale-on.png"
                    )
                    share = desk.evaluate(
                        "fetch('/api/remote?details=1').then(r => r.json())"
                        ".then(s => s.share_url)"
                    )
                    assert share.startswith("https://") and ".ts.net:" in share
                    phone = browser.new_context(**IPHONE).new_page()
                    phone.on("pageerror", lambda error: errors.append(str(error)))
                    phone.goto(share)
                    phone.wait_for_url("**/ui", timeout=20000)
                    assert "key=" not in phone.url, phone.url
                    expect(phone.locator("#remote-toggle")).to_be_attached(
                        timeout=20000
                    )
                    phone.screenshot(
                        path="/tmp/clauz3-availability-tailscale-phone.png"
                    )
                    assert phone.evaluate(NO_OVERFLOW), "phone workspace overflows"
                    desk.locator("#remote-action").click()
                    expect(desk.locator("#remote-state")).not_to_have_text("On")
                    served = subprocess.run(
                        ["tailscale", "serve", "status", "--json"],
                        capture_output=True,
                        text=True,
                        check=True,
                        timeout=5,
                    ).stdout
                    tcp = json.loads(served or "{}").get("TCP") or {}
                    assert str(port) not in tcp, f"serve entry survived Stop: {tcp}"
                assert not errors, errors
                browser.close()
        finally:
            process.terminate()
            process.wait(10)
    print("Availability checks passed; screenshots: /tmp/clauz3-availability-*.png")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tailscale", action="store_true")
    main(parser.parse_args().tailscale)
