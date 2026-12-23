"""Approval-service protocol for clauz3 run."""

import json
import os
import secrets
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from clauz3.approvals.decisions import (
    APPROVED_DECISIONS as APPROVED_DECISIONS,  # re-exported for compatibility
)
from clauz3.approvals.decisions import (
    Decision,
    UnknownDecisionError,
    parse_decision,
)
from clauz3.approvals.receipts import consent_digest, sign_receipt, signing_key

APPROVAL_SERVICE_ENV = "CLAUZ3_APPROVAL_SERVICE"
APPROVAL_URL_ENV = "CLAUZ3_APPROVAL_URL"
#: Bearer token the client presents to an auth-enabled approval service. Set by
#: the operator in the runner's environment to match the service's token.
APPROVAL_TOKEN_ENV = "CLAUZ3_APPROVAL_TOKEN"
APPROVAL_DECISION_TOKEN_ENV = "CLAUZ3_APPROVAL_DECISION_TOKEN"
APPROVAL_CONFIG = Path(".clauz3/approval-service.json")
DEFAULT_APPROVAL_TIMEOUT = 300.0
#: How long a signed receipt remains valid after issuance, in seconds.
DEFAULT_RECEIPT_TTL = 300.0


#: Machine-readable reason the service gives when nobody decided in time.
APPROVAL_EXPIRED = "approval_expired"
#: ``clauz3 run`` exit status when nobody decided before the approval wait ran
#: out (0 ran, 1 did not prove or failed at run time, 2 refused, 3 denied).
APPROVAL_EXPIRED_EXIT = 4


class ApprovalServiceError(Exception):
    """The approval service could not be reached or returned invalid data."""


#: What an expiry message adds for each answer to "was the request shown?".
_SHOWN = {
    True: "; the request was shown on an approval page, but nobody decided",
    False: "; the request was never shown on an approval page (was one open?)",
    None: "",
}


class ApprovalExpiredError(ApprovalServiceError):
    """Nobody approved or denied the request before the wait ran out.

    Nothing ran: execution needs a receipt, and none was issued. Distinct from
    an unreachable service and from a denial, so the agent and the UI can say
    that the right next step is to resubmit when the approver is ready.
    ``shown`` says whether an approval page displayed the request, when the
    service reported it (``None`` when unknown).

    >>> print(ApprovalExpiredError(303.2))  # doctest: +NORMALIZE_WHITESPACE
    approval timed out after 5 minutes; nothing ran.
    Resubmit the program when the approver is ready.
    >>> print(ApprovalExpiredError(300, shown=False))
    ... # doctest: +NORMALIZE_WHITESPACE
    approval timed out after 5 minutes; the request was never shown on an
    approval page (was one open?); nothing ran.
    Resubmit the program when the approver is ready.
    """

    def __init__(self, waited_seconds: float, *, shown: bool | None = None) -> None:
        self.waited_seconds = waited_seconds
        self.shown = shown
        super().__init__(
            f"approval timed out after {_duration(waited_seconds)}{_SHOWN[shown]}; "
            "nothing ran. Resubmit the program when the approver is ready."
        )


def request_shown(record: object) -> bool | None:
    """Whether a service record says an approval page displayed the request.

    ``None`` when the service does not track it (an older service), so the
    message makes no claim either way.

    >>> request_shown({"expires_at": 2.0, "first_shown_at": 1.0})
    True
    >>> request_shown({"expires_at": 2.0})
    False
    >>> request_shown({"status": "pending"}) is None
    True
    """
    if not isinstance(record, dict) or "expires_at" not in record:
        return None
    return record.get("first_shown_at") is not None


def _shown_so_far(
    service_url: str, request_id: object, headers: Mapping[str, str]
) -> bool | None:
    """Ask the service whether a page has shown ``request_id``; None if unknown."""
    if not isinstance(request_id, str) or not request_id:
        return None
    request = Request(
        f"{service_url.rstrip('/')}/requests/{quote(request_id, safe='')}",
        headers={k: v for k, v in headers.items() if k == "Authorization"},
    )
    try:
        with urlopen(request, timeout=2) as response:
            return request_shown(json.loads(response.read(2_000_001)))
    except (OSError, ValueError):
        # Only a diagnostic, after the wait already ran out: an unreachable
        # service or a bad answer leaves it unknown. (URLError, HTTPError and
        # timeouts are OSErrors.)
        return None


def expired_request_shown(detail: str) -> bool | None:
    """Whether a 503 expiry ``detail`` says an approval page showed the request.

    >>> expired_request_shown('{"detail": {"error": "approval_expired", '
    ...                       '"shown_at": 1797049199.2}}')
    True
    >>> expired_request_shown('{"detail": {"error": "approval_expired", '
    ...                       '"shown_at": null}}')
    False
    >>> expired_request_shown('{"detail": {"error": "approval_expired"}}') is None
    True
    """
    try:
        payload = json.loads(detail)
    except ValueError:
        return None
    body = payload.get("detail") if isinstance(payload, dict) else None
    if not isinstance(body, dict) or "shown_at" not in body:
        return None  # A service from before shown_at was reported.
    return body["shown_at"] is not None


def _duration(seconds: float) -> str:
    """A wait as people say it.

    >>> _duration(1), _duration(45), _duration(119.4), _duration(303)
    ('1 second', '45 seconds', '119 seconds', '5 minutes')
    """
    if seconds < 119.5:
        count = max(1, round(seconds))
        return f"{count} second{'s' if count != 1 else ''}"
    minutes = round(seconds / 60)
    return f"{minutes} minutes"


@dataclass(frozen=True)
class ApprovalResponse:
    decision: Decision
    request_id: str | None = None
    receipt: str | None = None
    feedback: str | None = None

    def __post_init__(self) -> None:
        # Fail closed for callers that bypass type checking with a plain string.
        object.__setattr__(self, "decision", parse_decision(self.decision))

    @property
    def approved(self) -> bool:
        return self.decision.approved


def configured_service_url(*, cwd: Path | None = None) -> str | None:
    """Return the externally configured approval-service URL, if any."""

    for env_name in (APPROVAL_SERVICE_ENV, APPROVAL_URL_ENV):
        value = os.environ.get(env_name)
        if value:
            return value.rstrip("/")

    root = Path.cwd() if cwd is None else cwd
    config_path = root / APPROVAL_CONFIG
    if not config_path.exists():
        return None
    try:
        payload = json.loads(config_path.read_text())
    except json.JSONDecodeError as exc:
        msg = f"invalid approval config {config_path}: {exc}"
        raise ApprovalServiceError(msg) from exc
    url = payload.get("url")
    if not isinstance(url, str) or not url:
        raise ApprovalServiceError(f"approval config {config_path} must contain a URL")
    return url.rstrip("/")


def submit_approval_request(
    service_url: str,
    payload: Mapping[str, object],
    *,
    timeout: float = DEFAULT_APPROVAL_TIMEOUT,
) -> ApprovalResponse:
    """Submit a run request to the approval service."""

    data = json.dumps(payload, sort_keys=True).encode()
    headers = {"Content-Type": "application/json"}
    token = os.environ.get(APPROVAL_TOKEN_ENV)
    if token:
        # Match the bearer token an auth-enabled service requires on POST.
        headers["Authorization"] = f"Bearer {token}"
    request = Request(
        f"{service_url.rstrip('/')}/requests",
        data=data,
        headers=headers,
        method="POST",
    )
    started = time.monotonic()
    try:
        with urlopen(request, timeout=timeout) as response:
            response_payload = _load_response(response.read())
    except HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        if exc.code == 503 and APPROVAL_EXPIRED in detail:
            raise ApprovalExpiredError(
                time.monotonic() - started, shown=expired_request_shown(detail)
            ) from exc
        raise ApprovalServiceError(
            f"approval service returned HTTP {exc.code}: {detail}",
        ) from exc
    except URLError as exc:
        raise ApprovalServiceError(f"approval service is unavailable: {exc}") from exc
    except TimeoutError as exc:
        # The service accepted the request (a refused or unreachable
        # connection is a URLError above) and then sent no decision within
        # ``timeout``: the human approval wait ran out on this side. That is
        # the usual case, as the service's own wait starts later (after it
        # re-checks the proof), so ask it whether the card was shown.
        raise ApprovalExpiredError(
            time.monotonic() - started,
            shown=_shown_so_far(service_url, payload.get("request_id"), headers),
        ) from exc

    try:
        decision = parse_decision(response_payload.get("decision"))
    except UnknownDecisionError as exc:
        raise ApprovalServiceError(f"invalid approval response: {exc}") from exc
    request_id = _optional_str(response_payload.get("request_id"))
    receipt = _optional_str(response_payload.get("receipt"))
    feedback = _optional_str(response_payload.get("feedback"))
    return ApprovalResponse(
        decision=decision,
        request_id=request_id,
        receipt=receipt,
        feedback=feedback,
    )


def load_mock_config(path: Path) -> dict[str, object]:
    """Load a mock approval-service config from JSON."""

    payload = json.loads(path.read_text())
    if not isinstance(payload, dict):
        raise ApprovalServiceError("mock approval config must be a JSON object")
    return dict(payload)


def serve_mock_approval_service(
    config: Mapping[str, object],
    *,
    host: str,
    port: int,
) -> None:
    """Run a blocking mock approval service for local testing."""

    with MockApprovalServer(config=config, host=host, port=port) as server:
        print(f"{APPROVAL_SERVICE_ENV}={server.url}", flush=True)
        server.serve_forever()


class MockApprovalServer:
    """Thread-friendly mock approval service for tests and demos."""

    def __init__(
        self,
        *,
        config: Mapping[str, object],
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        # Refuse a misspelled scripted decision here, not inside the handler
        # thread once a runner is already waiting on the reply.
        _mock_decision(config)
        self.requests: list[dict[str, object]] = []
        handler = _make_handler(config=dict(config), records=self.requests)
        self._server = ThreadingHTTPServer((host, port), handler)
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        host, port = cast(tuple[str, int], self._server.server_address)
        return f"http://{host}:{port}"

    def __enter__(self) -> "MockApprovalServer":
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            daemon=True,
        )
        self._thread.start()
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def serve_forever(self) -> None:
        self._server.serve_forever()


def _load_response(raw: bytes) -> dict[str, object]:
    try:
        payload = json.loads(raw.decode())
    except json.JSONDecodeError as exc:
        raise ApprovalServiceError(f"invalid approval response JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ApprovalServiceError("approval response must be a JSON object")
    return dict(payload)


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    raise ApprovalServiceError("approval response contains a non-string field")


def _make_handler(
    *,
    config: dict[str, object],
    records: list[dict[str, object]],
) -> type[BaseHTTPRequestHandler]:
    class MockApprovalHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != "/requests":
                self.send_error(404)
                return

            length = int(self.headers.get("Content-Length", "0"))
            try:
                request_payload = json.loads(self.rfile.read(length).decode())
            except json.JSONDecodeError:
                self.send_error(400, "invalid JSON")
                return
            if not isinstance(request_payload, dict):
                self.send_error(400, "request must be a JSON object")
                return

            request_record = dict(request_payload)
            records.append(request_record)
            response = approval_response_from_config(
                config=config,
                request_payload=request_record,
            )
            body = json.dumps(response, sort_keys=True).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            return

    return MockApprovalHandler


def approval_response_from_config(
    *,
    config: Mapping[str, object],
    request_payload: Mapping[str, object],
) -> dict[str, object]:
    request_id = request_id_from_payload(request_payload)
    required_hash = config.get("require_program_sha256")
    actual_hash = request_payload.get("program_sha256")
    if required_hash is not None and actual_hash != required_hash:
        return {
            "decision": Decision.REJECTED.value,
            "request_id": request_id,
            "feedback": "program hash did not match mock approval config",
        }

    decision = _mock_decision(config)
    response: dict[str, object] = {
        "decision": decision.value,
        "request_id": request_id,
    }
    feedback = config.get("feedback")
    if isinstance(feedback, str):
        response["feedback"] = feedback
    if decision.approved:
        response["receipt"] = _mock_receipt(
            config=config,
            request_id=request_id,
            request_payload=request_payload,
            decision=decision,
        )
    return response


def _mock_decision(config: Mapping[str, object]) -> Decision:
    """The decision a mock config scripts; ``approved_once`` when omitted.

    >>> _mock_decision({})
    <Decision.APPROVED_ONCE: 'approved_once'>
    >>> _mock_decision({"decision": "approved"})  # doctest: +ELLIPSIS
    Traceback (most recent call last):
        ...
    clauz3.approvals.decisions.UnknownDecisionError: decision 'approved' is not ...
    """

    return parse_decision(config.get("decision", Decision.APPROVED_ONCE))


def _mock_receipt(
    *,
    config: Mapping[str, object],
    request_id: str,
    request_payload: Mapping[str, object],
    decision: Decision,
) -> str:
    """Mint the receipt the mock service returns.

    When a signing key is provisioned (env ``CLAUZ3_APPROVAL_SIGNING_KEY``), sign
    an Ed25519 receipt bound to this request, program hash, and consent
    (guarantees + coverage) so it survives the runner's fail-closed verification;
    otherwise fall back to the legacy opaque string used by demos/tests that do
    not provision keys (the runner refuses such a receipt).
    """

    explicit = config.get("receipt")
    if isinstance(explicit, str):
        return explicit
    key = signing_key()
    if key is None:
        return f"mock-{request_id}"
    return sign_approval_receipt(
        signing_key_b64=key,
        request_id=request_id,
        request_payload=request_payload,
        decision=decision,
    )


def sign_approval_receipt(
    *,
    signing_key_b64: str,
    request_id: str,
    request_payload: Mapping[str, object],
    decision: Decision,
    asker: Mapping[str, object] | None = None,
) -> str:
    """Sign an Ed25519 receipt from a stored request record (mock & real service).

    ``asker`` is bound only when the service passes the asker it attested; it is
    never read from ``request_payload``, which a submitter controls.

    Binds the request id, the client-submitted ``program_sha256``, and the
    consent surface (guarantees + coverage) the human saw. The honest runner
    re-derives the program hash from the source it is about to execute and
    recomputes the same consent digest, so a receipt only verifies for the run
    it was issued for.
    """

    program_sha256 = request_payload.get("program_sha256")
    guarantees = request_payload.get("guarantees")
    consent = consent_digest(
        program_sha256=program_sha256 if isinstance(program_sha256, str) else "",
        guarantees=guarantees if isinstance(guarantees, list) else [],
        coverage=request_payload.get("coverage"),
    )
    return sign_receipt(
        signing_key_b64=signing_key_b64,
        request_id=request_id,
        program_sha256=program_sha256 if isinstance(program_sha256, str) else "",
        decision=decision,
        expires_at=time.time() + DEFAULT_RECEIPT_TTL,
        nonce=secrets.token_hex(16),
        consent_sha256=consent,
        asker=asker,
    )


def request_id_from_payload(request_payload: Mapping[str, object]) -> str:
    """Return the stable clauz3 request id for an approval request."""

    request_id = request_payload.get("request_id")
    if isinstance(request_id, str) and request_id:
        return request_id
    program_hash = request_payload.get("program_sha256")
    if isinstance(program_hash, str) and program_hash:
        return f"clr_{program_hash[:12]}"
    return "clr_unknown"
