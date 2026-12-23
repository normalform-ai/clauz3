"""Remembered decisions are verified authority, not cached execution receipts."""

import json
import re
import shutil
import sqlite3
import subprocess
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from html import escape
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from fastapi.testclient import TestClient

from clauz3.approvals.authority import ApprovedLayer
from clauz3.approvals.decisions import (
    APPROVED_DECISIONS,
    AUTO_DECISIONS,
    REMEMBERABLE_DECISIONS,
    Decision,
    UnknownDecisionError,
    is_approved,
)
from clauz3.approvals.descriptions import SCOPE_NOTES, render_guarantees
from clauz3.approvals.policy import ApprovalPolicy
from clauz3.approvals.profiles.store import ProfileStore, objects
from clauz3.approvals.profiles.verification import _engine_identity, verify
from clauz3.approvals.receipts import SIGNING_KEY_ENV, generate_keypair
from clauz3.approvals.service import create_approval_app
from clauz3.prover import prove_text
from clauz3.runner import build_approval_request
from clauz3.sessions.terminal_bridge import bound, render_request

ROOT = Path(__file__).resolve().parents[1]
OPERATOR = {"Authorization": "Bearer operator"}
AGENT = {"Authorization": "Bearer agent"}
SOURCE = """import clauz3
from cz3tools.email.trusted import contracts as emails
from cz3tools.email.trusted.effects import send_email

@clauz3.guarantee(emails.only(["bob@example.com"]))
@clauz3.guarantee(emails.at_most(1))
def main() -> None:
    send_email("bob@example.com", "hello")
"""


@pytest.fixture
def layer(tmp_path: Path) -> ApprovedLayer:
    project = tmp_path / "project"
    shutil.copytree(ROOT / "examples/email/cz3tools", project / "cz3tools")
    return ApprovedLayer((project / "cz3tools/email/trusted",), (project,))


def request(layer: ApprovedLayer, source: str = SOURCE) -> dict[str, object]:
    proofs = prove_text(
        source, trusted_roots=layer.trusted_roots, import_paths=layer.import_roots
    )
    return build_approval_request(
        source=source,
        source_name="<test>",
        target="main",
        proofs=proofs,
        trusted_roots=layer.trusted_roots,
        import_roots=layer.import_roots,
    )


def client(store: ProfileStore, layer: ApprovedLayer) -> TestClient:
    return TestClient(
        create_approval_app(
            profile=store,
            authorized_layers=(layer,),
            auth_token="agent",
            decision_token="operator",
            max_wait_seconds=0.01,
        )
    )


def decide(
    api: TestClient,
    payload: dict[str, object],
    *,
    decision: str = "approved_once",
    remember: bool = True,
) -> None:
    assert api.post("/requests", json=payload, headers=AGENT).status_code == 503
    response = api.post(
        f"/api/requests/{payload['request_id']}/decision",
        json={"decision": decision, "remember": remember},
        headers=OPERATOR,
    )
    assert response.status_code == 200, response.text


def test_remember_restart_changed_body_and_disable(
    tmp_path: Path, layer: ApprovedLayer, monkeypatch: pytest.MonkeyPatch
) -> None:
    signing, _ = generate_keypair()
    monkeypatch.setenv(SIGNING_KEY_ENV, signing)
    store = ProfileStore(
        tmp_path / "state/history.sqlite", project=layer.import_roots[0]
    )
    api = client(store, layer)
    first = request(layer)
    decide(api, first)
    restarted = client(ProfileStore(store.path, project=layer.import_roots[0]), layer)
    changed = request(layer, SOURCE.replace('"hello"', '"another message"'))
    response = restarted.post("/requests", json=changed, headers=AGENT)
    assert response.status_code == 200, response.text
    assert response.json()["decision"] == "auto_approved"
    again = restarted.post("/requests", json=changed, headers=AGENT)
    assert again.json()["receipt"] != response.json()["receipt"]
    snapshot = restarted.get("/api/profile", headers=OPERATOR).json()
    assert len(snapshot["history"]) == 3
    assert "receipt" not in json.dumps(snapshot)
    assert signing not in store.path.read_bytes().decode(errors="ignore")
    rule = snapshot["rules"][0]["id"]
    assert (
        restarted.post(
            "/api/profile/disable", json={"id": rule}, headers=OPERATOR
        ).status_code
        == 200
    )
    assert restarted.post("/requests", json=changed, headers=AGENT).status_code == 503


def test_historical_curation_auth_and_rejection(
    tmp_path: Path, layer: ApprovedLayer
) -> None:
    store = ProfileStore(tmp_path / "history.sqlite", project=layer.import_roots[0])
    api = client(store, layer)
    payload = request(layer)
    decide(api, payload, decision="rejected", remember=False)
    event = objects(store.snapshot()["history"])[0]["id"]
    assert api.get("/api/profile", headers=AGENT).status_code == 401
    assert api.get("/ui/profile").status_code == 401
    assert (
        api.post("/api/profile/remember", json={"id": event}, headers=AGENT).status_code
        == 401
    )
    assert (
        api.post(
            "/api/profile/remember", json={"id": event}, headers=OPERATOR
        ).status_code
        == 200
    )
    restarted = client(store, layer)
    response = restarted.post("/requests", json=payload, headers=AGENT)
    assert response.json()["decision"] == "auto_rejected"
    assert "receipt" not in response.json()
    restarted.get("/ui/login?key=operator")
    page = restarted.get("/ui/profile")
    assert "Approval profile &amp; history" in page.text
    assert "/ui/approval-assets/profile.js" in page.text
    snapshot = restarted.get("/api/profile").json()
    assert snapshot["rules"][0]["decision"] == "deny"
    assert snapshot["rules"][0]["enabled"] == 1


def test_signature_binds_contract_project_and_code(
    tmp_path: Path, layer: ApprovedLayer
) -> None:
    payload = request(layer)
    project = str(layer.import_roots[0])
    original = verify(payload, layer, project=project)
    changed = request(layer, SOURCE.replace("at_most(1)", "at_most(2)"))
    assert verify(changed, layer, project=project)["signature"] != original["signature"]
    assert (
        verify(payload, layer, project=str(tmp_path))["signature"]
        != original["signature"]
    )
    contracts = layer.trusted_roots[0] / "contracts.py"
    contracts.write_text(contracts.read_text() + "\n# updated trusted library\n")
    assert verify(payload, layer, project=project)["signature"] != original["signature"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("guarantees", ["emails.none()"]),
        ("program_sha256", "forged"),
        ("coverage", [{"status": "covered"}]),
    ],
)
def test_forged_consent_is_never_remembered(
    layer: ApprovedLayer, field: str, value: object
) -> None:
    payload = request(layer)
    payload[field] = value
    with pytest.raises(ValueError, match="independent verification failed"):
        verify(payload, layer, project=str(layer.import_roots[0]))


def test_failed_verification_is_manual_and_unrememberable(
    tmp_path: Path, layer: ApprovedLayer, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = ProfileStore(tmp_path / "history.sqlite", project=layer.import_roots[0])
    api = client(store, layer)
    payload = request(layer)
    decide(api, payload)

    def timeout(*args: object, **kwargs: object) -> dict[str, object]:
        raise subprocess.TimeoutExpired("verifier", 20)

    monkeypatch.setattr("clauz3.approvals.service.verify_profile", timeout)
    payload["profile_eligible"] = True
    payload["contract_descriptions"] = {
        "emails.at_most(1)": {"text": "Forged sentence"}
    }
    payload["contract_identities"] = {
        "emails.at_most(1)": {"symbol": "Forged identity", "call": "forged()"}
    }
    assert api.post("/requests", json=payload, headers=AGENT).status_code == 503
    api.get("/ui/login?key=operator")
    assert "Forged sentence" not in api.get("/ui").text
    assert "Forged identity" not in api.get("/ui").text
    response = api.post(
        f"/api/requests/{payload['request_id']}/decision",
        json={"decision": "approved_once", "remember": True},
        headers=OPERATOR,
    )
    assert response.status_code == 400
    assert api.get(f"/requests/{payload['request_id']}").json()["status"] == "pending"


def test_store_deny_wins_and_projects_are_isolated(tmp_path: Path) -> None:
    store = ProfileStore(tmp_path / "history.sqlite", project=tmp_path / "project")
    basis: dict[str, object] = {"signature": "test"}
    first = store.record({}, basis)
    second = store.record({}, basis)
    store.decide(first, Decision.APPROVED_ONCE, remember=True)
    store.decide(second, Decision.REJECTED, remember=True)
    match = store.match("test")
    assert match and match["decision"] == "deny"
    store.disable(str(match["id"]))
    assert cast(dict[str, object], store.match("test"))["decision"] == "allow"
    other = ProfileStore(store.path, project=tmp_path / "elsewhere")
    assert other.match("test") is None
    assert not other.snapshot()["history"]
    with pytest.raises(ValueError):
        other.remember(first)


def test_profiles_cannot_override_explicit_policy(tmp_path: Path) -> None:
    store = ProfileStore(tmp_path / "history.sqlite", project=tmp_path)
    with pytest.raises(ValueError, match="cannot yet be combined"):
        create_approval_app(profile=store, policy=ApprovalPolicy((), ()))


def test_unidentifiable_native_solver_cannot_have_signature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "clauz3.approvals.profiles.verification.distribution",
        lambda name: SimpleNamespace(files=None),
    )
    with pytest.raises(ValueError, match="cannot identify"):
        _engine_identity()


def test_trusted_documentation_survives_restart_and_escapes_html(
    tmp_path: Path, layer: ApprovedLayer
) -> None:
    contracts = layer.trusted_roots[0] / "contracts.py"
    contracts.write_text(
        contracts.read_text()
        .replace(
            "Guarantee that every sent email targets one of these addresses.",
            'Recipients must be allowed.\n\n    <script>alert("doc")</script>',
        )
        .replace(
            "@contract\ndef at_most",
            '@contract(description="At most {count} email calls are permitted.")\n'
            "def at_most",
        )
    )
    store = ProfileStore(tmp_path / "history.sqlite", project=layer.import_roots[0])
    api = client(store, layer)
    payload = request(layer)
    payload["contract_documentation"] = {
        "emails.at_most(1)": "Forged description: anything is allowed."
    }
    payload["contract_descriptions"] = {
        "emails.at_most(1)": {"text": "Forged sentence"}
    }
    payload["library_mock_declarations"] = {
        "kind": "mock",
        "declared_mock": ["Forged mock declaration"],
    }
    payload["contract_identities"] = {
        "emails.at_most(1)": {"symbol": "Forged identity", "call": "forged()"}
    }
    decide(api, payload)
    api.get("/ui/login?key=operator")
    live = api.get("/ui").text
    assert "Recipients must be allowed." in live
    assert "&lt;script&gt;" in live
    assert '<script>alert("doc")</script>' not in live
    assert "Forged description" not in live
    assert "Guarantee that at most count emails are sent." in live
    assert "At most 1 email calls are permitted." in live
    assert "Forged sentence" not in live
    assert "Includes simulated tools" in live
    assert "Forged mock declaration" not in live
    assert "Forged identity" not in live
    assert "email.at_most(count=1)" in live
    assert "cz3tools.email.trusted.contracts.at_most" in live
    assert "Source and documentation" in live
    assert "Contract source at verification" in live
    assert "🧪 Mock" in live

    # History uses the approved snapshot, even if the installed docs change.
    contracts.write_text(
        contracts.read_text()
        .replace("Recipients", "CHANGED")
        .replace("At most {count} email calls are permitted.", "CHANGED {count}.")
    )
    restarted = client(store, layer)
    restarted.get("/ui/login?key=operator")
    page = restarted.get("/ui/profile")
    assert "/ui/approval-assets/guarantees.js" in page.text
    assert restarted.get("/ui/approval-assets/guarantees.js").status_code == 200
    snapshot = restarted.get("/api/profile").json()
    history = json.dumps(snapshot)
    assert "Recipients must be allowed." in history
    assert "CHANGED" not in history
    assert "Forged description" not in history
    assert "At most 1 email calls are permitted." in history
    saved = cast(dict[str, object], objects(store.snapshot()["history"])[0]["record"])
    descriptions = cast(dict[str, dict[str, object]], saved["contract_descriptions"])
    assert descriptions["emails.at_most(1)"]["parameters"] == {"count": 1}
    identities = cast(dict[str, dict[str, object]], saved["contract_identities"])
    assert identities["emails.at_most(1)"]["call"] == "email.at_most(count=1)"
    assert "Recipients must be allowed." in str(
        identities["emails.only(['bob@example.com'])"]["source_code"]
    )
    assert "Forged identity" not in history


def test_legacy_guarantees_render_without_documentation() -> None:
    assert render_guarantees({"guarantees": ["rules.read_only()"]}) == (
        '<li><code class="contract-expression">rules.read_only()</code>'
        '<p class="contract-identity-unavailable">'
        "Resolved identity not recorded.</p></li>"
    )


def test_manual_service_does_not_trust_submitted_documentation() -> None:
    api = TestClient(create_approval_app(max_wait_seconds=0.01))
    response = api.post(
        "/requests",
        json={
            "request_id": "forged-docs",
            "guarantees": ["rules.read_only()"],
            "contract_documentation": {"rules.read_only()": "Forged description"},
            "contract_descriptions": {"rules.read_only()": {"text": "Forged sentence"}},
            "contract_identities": {
                "rules.read_only()": {"symbol": "Forged identity", "call": "forged()"}
            },
        },
    )
    assert response.status_code == 503
    page = api.get("/ui").text
    assert "rules.read_only()" in page
    assert "Forged description" not in page
    assert "Forged sentence" not in page
    assert "Forged identity" not in page


def test_pending_request_cannot_change_verification_context(
    tmp_path: Path, layer: ApprovedLayer, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = ProfileStore(tmp_path / "history.sqlite", project=layer.import_roots[0])
    api = client(store, layer)
    payload = request(layer)
    assert api.post("/requests", json=payload, headers=AGENT).status_code == 503

    def changed(*args: object, **kwargs: object) -> dict[str, object]:
        return {"signature": "different verified layer"}

    monkeypatch.setattr("clauz3.approvals.service.verify_profile", changed)
    response = api.post("/requests", json=payload, headers=AGENT)
    assert response.status_code == 409
    assert len(objects(store.snapshot()["history"])) == 1


def test_false_proof_and_unapproved_roots_cannot_use_profile(
    tmp_path: Path, layer: ApprovedLayer
) -> None:
    payload = request(
        layer,
        SOURCE.replace(
            'send_email("bob@example.com",', 'send_email("ceo@example.com",'
        ),
    )
    payload["proofs"] = [{"conclusion": "proved!"}]
    with pytest.raises(ValueError, match="independent verification failed"):
        verify(payload, layer, project=str(layer.import_roots[0]))
    store = ProfileStore(tmp_path / "history.sqlite", project=layer.import_roots[0])
    payload["trusted_roots"] = [str(tmp_path / "untrusted")]
    assert (
        client(store, layer).post("/requests", json=payload, headers=AGENT).status_code
        == 403
    )
    assert not store.snapshot()["history"]


def test_concurrent_promotion_is_idempotent_and_atomic(tmp_path: Path) -> None:
    store = ProfileStore(tmp_path / "history.sqlite", project=tmp_path)
    event = store.record({}, {"signature": "verified"})
    store.decide(event, Decision.APPROVED_ONCE)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(store.remember, [event] * 8))
    assert len(set(results)) == 1
    assert len(objects(store.snapshot()["rules"])) == 1
    ineligible = store.record({}, None)
    with pytest.raises(ValueError, match="no verified"):
        store.decide(ineligible, Decision.APPROVED_ONCE, remember=True)
    history = objects(store.snapshot()["history"])
    assert (
        next(item for item in history if item["id"] == ineligible)["decision"] is None
    )


def test_unknown_decision_is_refused_and_never_stored(
    tmp_path: Path, layer: ApprovedLayer
) -> None:
    # Issue #62: "approved" used to be answered 200, stored in the history, and
    # shown on the profile page as an approval of a request that was denied.
    store = ProfileStore(tmp_path / "history.sqlite", project=layer.import_roots[0])
    api = client(store, layer)
    payload = request(layer)
    assert api.post("/requests", json=payload, headers=AGENT).status_code == 503
    refused = api.post(
        f"/api/requests/{payload['request_id']}/decision",
        json={"decision": "approved", "remember": True},
        headers=OPERATOR,
    )
    assert refused.status_code == 400
    assert "decision 'approved' is not one of" in refused.json()["detail"]
    assert api.get(f"/requests/{payload['request_id']}").json()["status"] == "pending"
    (event,) = objects(store.snapshot()["history"])
    assert event["decision"] is None
    assert not store.snapshot()["rules"]

    decide(api, payload, decision="rejected", remember=False)
    (event,) = objects(store.snapshot()["history"])
    assert event["decision"] == "rejected"


def test_store_refuses_to_write_an_unknown_decision(tmp_path: Path) -> None:
    store = ProfileStore(tmp_path / "history.sqlite", project=tmp_path)
    event = store.record({}, {"signature": "verified"})
    with pytest.raises(UnknownDecisionError):
        store.decide(event, cast(Decision, "approved"))
    assert objects(store.snapshot()["history"])[0]["decision"] is None


@pytest.mark.parametrize("legacy", ["approved", "approve", "Approved_Once"])
def test_legacy_unknown_history_rows_are_never_approvals(
    tmp_path: Path, layer: ApprovedLayer, legacy: str
) -> None:
    # A store written before the vocabulary was closed may hold any string.
    # It still opens, keeps the row as recorded, and never treats it as an
    # approval or lets it become a rule.
    path = tmp_path / "history.sqlite"
    store = ProfileStore(path, project=layer.import_roots[0])
    event = store.record({"request_id": "clr_legacy"}, {"signature": "verified"})
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE history SET decision=? WHERE id=?", (legacy, event))

    reopened = ProfileStore(path, project=layer.import_roots[0])
    (row,) = objects(reopened.snapshot()["history"])
    assert row["decision"] == legacy
    assert not is_approved(row["decision"])
    with pytest.raises(ValueError, match="only a human approval or rejection"):
        reopened.remember(event)
    assert reopened.match("verified") is None

    api = client(reopened, layer)
    response = api.post("/api/profile/remember", json={"id": event}, headers=OPERATOR)
    assert response.status_code == 400
    assert not reopened.snapshot()["rules"]


def _js_strings(source: str, name: str) -> set[str]:
    match = re.search(rf"const {name} = \[(.*?)\];", source, re.DOTALL)
    assert match, name
    return set(re.findall(r'"([a-z_]+)"', match.group(1)))


def test_profile_page_uses_the_closed_vocabulary() -> None:
    source = (ROOT / "src/clauz3/approvals/web/profile.js").read_text()
    assert _js_strings(source, "APPROVED") == set(APPROVED_DECISIONS)
    assert _js_strings(source, "AUTOMATIC") == set(AUTO_DECISIONS)
    assert _js_strings(source, "REMEMBERABLE") == set(REMEMBERABLE_DECISIONS)
    labels = re.search(r"const labels = \{(.*?)\};", source, re.DOTALL)
    assert labels
    assert set(re.findall(r"^\s*([a-z_]+):", labels.group(1), re.M)) == set(Decision)
    # Substring matching is what showed "approved" as an approval (issue #62).
    assert '.includes("approved")' not in source


def test_row_arguments_get_verified_identity_but_cannot_be_remembered(
    tmp_path: Path, layer: ApprovedLayer
) -> None:
    contracts = layer.trusted_roots[0] / "contracts.py"
    contracts.write_text(
        contracts.read_text()
        + "\nfrom clauz3 import Row\n"
        + "class Recipient(Row):\n    email: str\n"
        + "@contract\ndef from_rows(schema: type[Row]) -> ContractSpec:\n"
        + '    """No email calls are permitted."""\n'
        + "    return Email.empty()\n"
    )
    source = """import clauz3
from cz3tools.email.trusted import contracts as rules
from cz3tools.email.trusted.contracts import Recipient

@clauz3.guarantee(rules.from_rows(Recipient))
def main() -> None:
    pass
"""
    store = ProfileStore(tmp_path / "history.sqlite", project=layer.import_roots[0])
    api = client(store, layer)
    payload = request(layer, source)
    assert api.post("/requests", json=payload, headers=AGENT).status_code == 503
    api.get("/ui/login?key=operator")
    page = api.get("/ui").text
    assert "email.from_rows(schema=cz3tools.email.trusted.contracts.Recipient)" in page
    assert "cz3tools.email.trusted.contracts.from_rows" in page
    assert "No email calls are permitted." in page
    response = api.post(
        f"/api/requests/{payload['request_id']}/decision",
        json={"decision": "approved_once", "remember": True},
        headers=OPERATOR,
    )
    assert response.status_code == 400
    response = api.post(
        f"/api/requests/{payload['request_id']}/decision",
        json={"decision": "approved_once"},
        headers=OPERATOR,
    )
    assert response.status_code == 200


def test_authorized_manual_service_gets_verified_identity(layer: ApprovedLayer) -> None:
    api = TestClient(
        create_approval_app(authorized_layers=(layer,), max_wait_seconds=0.01)
    )
    assert api.post("/requests", json=request(layer)).status_code == 503
    assert "cz3tools.email.trusted.contracts.at_most" in api.get("/ui").text


def test_an_expired_request_never_shown_is_recorded_as_such(
    tmp_path: Path, layer: ApprovedLayer
) -> None:
    store = ProfileStore(tmp_path / "history.sqlite", project=layer.import_roots[0])
    api = client(store, layer)
    payload = request(layer)
    response = api.post("/requests", json=payload, headers=AGENT)
    assert response.status_code == 503
    assert response.json()["detail"]["shown_at"] is None
    [event] = objects(store.snapshot()["history"])
    assert event["decision"] is None
    assert event["expired"] is not None
    assert event["shown"] is None
    record = api.get(f"/requests/{payload['request_id']}", headers=AGENT).json()
    assert "first_shown_at" not in record and record["expired_at"]


def waiting_client(
    store: ProfileStore, layer: ApprovedLayer, wait: float
) -> TestClient:
    return TestClient(
        create_approval_app(
            profile=store,
            authorized_layers=(layer,),
            auth_token="agent",
            decision_token="operator",
            max_wait_seconds=wait,
        )
    )


def await_record(api: TestClient, request_id: object) -> dict[str, object]:
    """The service's record once a submission in another thread has made it."""
    for _ in range(1000):
        response = api.get(f"/requests/{request_id}", headers=AGENT)
        if response.status_code == 200:
            return cast(dict[str, object], response.json())
        time.sleep(0.01)
    raise AssertionError(f"{request_id} was never recorded")


def test_only_requests_a_page_displays_count_as_shown(
    tmp_path: Path, layer: ApprovedLayer
) -> None:
    store = ProfileStore(tmp_path / "history.sqlite", project=layer.import_roots[0])
    api = waiting_client(store, layer, 5.0)
    seen = request(layer)
    unseen = request(layer, SOURCE.replace('"hello"', '"another message"'))
    # Timing fields belong to the service; a submission cannot preset them.
    seen["first_shown_at"] = 1.0
    with ThreadPoolExecutor(2) as pool:
        waits = [
            pool.submit(api.post, "/requests", json=body, headers=AGENT)
            for body in (seen, unseen)
        ]
        assert "first_shown_at" not in await_record(api, seen["request_id"])
        await_record(api, unseen["request_id"])
        # Signing in redirects to the list, which shows every pending card.
        api.get("/ui/login", params={"key": "operator"}, follow_redirects=False)
        # The seen request's own page is open: it polls every card, but only
        # its own is on screen.
        rows = api.get("/ui/rows", params={"shown": str(seen["request_id"])}).text
        assert re.search(
            r'data-expires-at="[\d.]+">Waiting for a decision: \d+ s', rows
        )
        shown_at = await_record(api, seen["request_id"])["first_shown_at"]
        assert shown_at is not None
        api.get("/ui/rows", params={"shown": f"{seen['request_id']},clr_unknown"})
        assert await_record(api, seen["request_id"])["first_shown_at"] == shown_at
        assert "first_shown_at" not in await_record(api, unseen["request_id"])
        responses = [wait.result(timeout=30) for wait in waits]
    assert [r.status_code for r in responses] == [503, 503]
    assert responses[0].json()["detail"]["shown_at"] == shown_at
    assert responses[1].json()["detail"]["shown_at"] is None
    events = {
        cast(dict[str, object], e["record"])["request_id"]: e
        for e in objects(store.snapshot()["history"])
    }
    assert events[seen["request_id"]]["shown"] == shown_at
    assert events[unseen["request_id"]]["shown"] is None
    assert all(event["expired"] for event in events.values())
    detail = api.get(f"/ui/requests/{seen['request_id']}").text
    assert "this request has expired and nothing ran" in detail


def eventually(check: Callable[[], bool]) -> None:
    for _ in range(3000):
        if check():
            return
        time.sleep(0.01)
    raise AssertionError("condition never held")


def test_a_resubmitted_request_is_waiting_again_not_expired(
    tmp_path: Path, layer: ApprovedLayer
) -> None:
    """The expiry message says to resubmit; the history must then agree."""
    store = ProfileStore(tmp_path / "history.sqlite", project=layer.import_roots[0])
    api = waiting_client(store, layer, 5.0)
    payload = request(layer)

    def expired() -> object:
        [event] = objects(store.snapshot()["history"])
        return event["expired"]

    def expires_at() -> object:
        return await_record(api, payload["request_id"]).get("expires_at")

    # Shown, then expired with nobody deciding.
    with ThreadPoolExecutor(1) as pool:
        expiring = pool.submit(api.post, "/requests", json=payload, headers=AGENT)
        await_record(api, payload["request_id"])
        api.get("/ui/login", params={"key": "operator"}, follow_redirects=False)
        api.get("/ui/rows", params={"shown": str(payload["request_id"])})
        assert expiring.result(timeout=60).json()["detail"]["shown_at"] is not None
    assert expired() is not None
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(api.post, "/requests", json=payload, headers=AGENT)
        eventually(lambda: expired() is None)  # pending again
        # Shown before it expired, but not during this new wait, and the
        # history agrees with the service.
        assert "first_shown_at" not in await_record(api, payload["request_id"])
        [event] = objects(store.snapshot()["history"])
        assert event["shown"] is None
        api.get("/ui/rows", params={"shown": str(payload["request_id"])})
        shown_at = await_record(api, payload["request_id"])["first_shown_at"]
        first_expiry = expires_at()
        # A second waiter for the same request, before the first runs out.
        second = pool.submit(api.post, "/requests", json=payload, headers=AGENT)
        eventually(lambda: expires_at() != first_expiry)
        # The same card: when it was first shown carries over.
        assert await_record(api, payload["request_id"])["first_shown_at"] == shown_at
        assert first.result(timeout=30).json()["detail"]["shown_at"] == shown_at
        # The first wait ran out, but the second still waits on the same card.
        assert "expired_at" not in await_record(api, payload["request_id"])
        assert expired() is None
        assert second.result(timeout=30).status_code == 503
    assert expired() is not None
    final = await_record(api, payload["request_id"])
    assert "expired_at" in final
    [event] = objects(store.snapshot()["history"])
    assert event["shown"] == final["first_shown_at"] == shown_at


def test_request_events_leave_the_history_table_as_older_builds_wrote_it(
    tmp_path: Path, layer: ApprovedLayer
) -> None:
    """Other clauz3 builds share this file and insert history rows by position."""
    store = ProfileStore(tmp_path / "history.sqlite", project=layer.import_roots[0])
    with closing(sqlite3.connect(store.path)) as db, db:
        columns = [row[1] for row in db.execute("PRAGMA table_info(history)")]
        db.execute(
            "INSERT INTO history VALUES (?, ?, ?, ?, ?, ?, NULL, NULL)",
            ("old", store.project, 1.0, None, None, "{}"),
        )
    assert columns == [
        "id", "project", "created", "signature", "basis", "record", "decision",
        "rule_id",
    ]  # fmt: skip
    store.shown("old", 2.0)
    store.shown("old", 3.0)
    store.expired("old", 4.0)
    other = ProfileStore(store.path, project=tmp_path / "another project")
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute(
            "INSERT INTO history VALUES (?, ?, ?, ?, ?, ?, NULL, NULL)",
            ("theirs", other.project, 1.0, None, None, "{}"),
        )
    store.expired("theirs", 5.0)  # not this store's project: ignored
    store.rewait("theirs", 5.0)
    other.expired("theirs", 6.0)
    store.rewait("theirs", None)  # nor can this store clear it
    [event] = objects(store.snapshot()["history"])
    assert (event["shown"], event["expired"]) == (2.0, 4.0)
    [theirs] = objects(other.snapshot()["history"])
    assert (theirs["shown"], theirs["expired"]) == (None, 6.0)
    store.clear()
    with closing(sqlite3.connect(store.path)) as db:
        # Only the other project's event is left.
        assert db.execute("SELECT count(*) FROM request_events").fetchone() == (1,)


def test_a_new_wait_resets_the_history_events(
    tmp_path: Path, layer: ApprovedLayer
) -> None:
    """Shown, expired, resubmitted: unseen unless its card carried over."""
    store = ProfileStore(tmp_path / "history.sqlite", project=layer.import_roots[0])
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute(
            "INSERT INTO history VALUES (?, ?, ?, ?, ?, ?, NULL, NULL)",
            ("row", store.project, 1.0, None, None, "{}"),
        )

    def events() -> tuple[object, object]:
        [event] = objects(store.snapshot()["history"])
        return event["shown"], event["expired"]

    store.shown("row", 2.0)
    store.expired("row", 3.0)
    store.rewait("row", None)
    assert events() == (None, None)
    store.shown("row", 4.0)
    store.rewait("row", 4.0)  # a second waiter on a card already shown
    assert events() == (4.0, None)


#: One guarantee checked on every path, one only on runs that complete
#: (``shares_value`` has no safety part).
SCOPED_SOURCE = """import clauz3
from cz3tools.email.trusted import contracts as emails
from cz3tools.email.trusted.effects import send_email

@clauz3.guarantee(emails.only(["bob@example.com"]))
@clauz3.guarantee(emails.same_content("bob@example.com", "bob@example.com"))
def main() -> None:
    send_email("bob@example.com", "hello")
"""
ONLY = "emails.only(['bob@example.com'])"
SAME = "emails.same_content('bob@example.com', 'bob@example.com')"


def test_completion_scopes_come_from_verification_not_the_submitter(
    tmp_path: Path, layer: ApprovedLayer
) -> None:
    """The card's "holds if the run completes" note is the verifier's.

    The submitter claims the safety guarantee is completion-only and omits
    the note for the one that is. The live card, the saved history and the
    fields a terminal decision is bound to all carry the verified scopes.
    """

    store = ProfileStore(tmp_path / "history.sqlite", project=layer.import_roots[0])
    api = client(store, layer)
    payload = request(layer, SCOPED_SOURCE)
    payload["contract_scopes"] = {ONLY: "completion"}
    decide(api, payload)
    verified = {SAME: "completion"}

    api.get("/ui/login?key=operator")
    live = api.get("/ui").text
    note = escape(SCOPE_NOTES["completion"])
    assert live.count(note) == 1
    (noted,) = [item for item in live.split("<li>") if note in item]
    assert "same_content" in noted
    assert "only(" not in noted

    saved = cast(dict[str, object], objects(store.snapshot()["history"])[0]["record"])
    assert saved["contract_scopes"] == verified
    assert bound(saved)["contract_scopes"] == verified
    assert SCOPE_NOTES["completion"] in render_request(saved)


def test_manual_service_shows_no_submitted_scope() -> None:
    api = TestClient(create_approval_app(max_wait_seconds=0.01))
    response = api.post(
        "/requests",
        json={
            "request_id": "forged-scope",
            "guarantees": ["rules.read_only()"],
            "contract_scopes": {"rules.read_only()": "completion"},
        },
    )
    assert response.status_code == 503
    assert escape(SCOPE_NOTES["completion"]) not in api.get("/ui").text
