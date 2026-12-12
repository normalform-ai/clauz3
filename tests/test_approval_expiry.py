"""An approval wait that runs out says so, distinct from errors and denials."""

import io
import json
import socket
import sys
import threading
from collections.abc import Iterator
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request

import pytest
from _pytest.capture import CaptureFixture
from fastapi.testclient import TestClient

from clauz3.approvals import client as appr
from clauz3.approvals import service
from clauz3.approvals.client import (
    APPROVAL_EXPIRED_EXIT,
    APPROVAL_SERVICE_ENV,
    ApprovalExpiredError,
    ApprovalServiceError,
    submit_approval_request,
)
from clauz3.approvals.receipts import SIGNING_KEY_ENV, VERIFY_KEY_ENV, generate_keypair
from clauz3.approvals.service import create_approval_app
from clauz3.cli import main

ROOT = Path(__file__).resolve().parents[1]
EMAIL_ROOT = ROOT / "examples/email"

PROGRAM = """
import clauz3
from cz3tools.email.trusted import contracts as emails
from cz3tools.email.trusted.effects import send_email


@clauz3.guarantee(emails.only(["bob@example.com"]))
@clauz3.guarantee(emails.unique_recipients())
def main() -> None:
    send_email("bob@example.com", "Report is ready")
"""


@pytest.fixture
def silent_service() -> Iterator[str]:
    """Accepts the request and never decides, like an absent approver."""
    listener = socket.create_server(("127.0.0.1", 0))
    held: list[socket.socket] = []
    stop = threading.Event()

    def accept() -> None:
        listener.settimeout(0.1)
        while not stop.is_set():
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                continue
            held.append(connection)

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    stop.set()
    thread.join(timeout=2)
    for connection in held:
        connection.close()
    listener.close()


def test_client_wait_running_out_is_an_expiry(silent_service: str) -> None:
    with pytest.raises(ApprovalExpiredError) as caught:
        submit_approval_request(silent_service, {"program": ""}, timeout=0.3)
    assert caught.value.waited_seconds >= 0.3
    assert "nothing ran" in str(caught.value)
    assert "Resubmit the program when the approver is ready" in str(caught.value)


def test_service_wait_running_out_is_an_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    # The service's own bounded wait, as it actually answers.
    api = TestClient(create_approval_app(max_wait_seconds=0.01))
    response = api.post(
        "/requests",
        json={"request_id": "clr_x", "program": "", "program_sha256": "0"},
    )
    assert response.status_code == 503

    def answered(request: object, timeout: float = 0.0) -> object:
        raise HTTPError(
            "http://approval.test/requests",
            503,
            "Service Unavailable",
            Message(),
            io.BytesIO(response.content),
        )

    monkeypatch.setattr(appr, "urlopen", answered)
    with pytest.raises(ApprovalExpiredError):
        submit_approval_request("http://approval.test", {"program": ""})


def test_unreachable_service_is_not_an_expiry() -> None:
    with socket.create_server(("127.0.0.1", 0)) as probe:
        port = probe.getsockname()[1]
    with pytest.raises(ApprovalServiceError) as caught:
        submit_approval_request(f"http://127.0.0.1:{port}", {}, timeout=1)
    assert not isinstance(caught.value, ApprovalExpiredError)


def test_cli_reports_expiry_with_its_own_exit_status(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: CaptureFixture[str],
    silent_service: str,
) -> None:
    signing, verify = generate_keypair()
    monkeypatch.setenv(SIGNING_KEY_ENV, signing)
    monkeypatch.setenv(VERIFY_KEY_ENV, verify)
    monkeypatch.setenv("CLAUZ3_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv(APPROVAL_SERVICE_ENV, silent_service)
    monkeypatch.setattr(sys, "stdin", io.StringIO(PROGRAM))
    code = main(
        [
            "run",
            "--trusted-root",
            str(EMAIL_ROOT / "cz3tools/email/trusted"),
            "--import-root",
            str(EMAIL_ROOT),
            "--approval-timeout",
            "0.3",
        ]
    )
    assert code == APPROVAL_EXPIRED_EXIT
    err = capsys.readouterr().err
    assert "approval expired: approval timed out after 1 second" in err
    assert "runtime error" not in err
    assert not (tmp_path / "cache/consumed-receipts.txt").exists()


def test_service_doctests() -> None:
    """The client's run in tests/test_decisions.py."""
    import doctest

    result = doctest.testmod(service)
    assert result.attempted and not result.failed


@pytest.mark.parametrize(
    ("answer", "shown"),
    [
        ({"request_id": "clr_x", "expires_at": 2.0, "first_shown_at": 1.0}, True),
        ({"request_id": "clr_x", "expires_at": 2.0}, False),
        (None, None),  # the service does not answer
    ],
)
def test_a_client_side_timeout_asks_whether_the_request_was_shown(
    monkeypatch: pytest.MonkeyPatch, answer: dict[str, object] | None, shown: bool
) -> None:
    """The default: the client's wait runs out before the service's 503."""
    asked: list[tuple[str, str | None]] = []

    def service(request: Request, timeout: float = 0.0) -> io.BytesIO:
        if request.get_method() == "POST":
            raise TimeoutError("timed out")
        asked.append((request.full_url, request.get_header("Authorization")))
        if answer is None:
            raise URLError("down")
        return io.BytesIO(json.dumps(answer).encode())

    monkeypatch.setattr(appr, "urlopen", service)
    monkeypatch.setenv("CLAUZ3_APPROVAL_TOKEN", "agent")
    with pytest.raises(ApprovalExpiredError) as caught:
        submit_approval_request("http://s", {"request_id": "clr_x"}, timeout=0.1)
    assert caught.value.shown is shown
    assert asked == [("http://s/requests/clr_x", "Bearer agent")]
