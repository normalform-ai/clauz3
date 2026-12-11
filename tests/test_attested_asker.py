"""C3: the session host attests who asked; programs and agents cannot.

The host sets the asker with its approver credential; each new request carries
it as a service-set field, policy rules select on its kind, and the signed
receipt names it.
"""

import doctest
import shutil
import threading
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from clauz3.approvals import asker as asker_module
from clauz3.approvals import policy as policy_module
from clauz3.approvals import receipts as receipts_module
from clauz3.approvals import service as service_module
from clauz3.approvals.authority import ApprovedLayer
from clauz3.approvals.client import request_id_from_payload, sign_approval_receipt
from clauz3.approvals.decisions import Decision
from clauz3.approvals.policy import (
    ApprovalPolicyError,
    approval_policy_from_dict,
    evaluate_policy,
)
from clauz3.approvals.profiles.store import ProfileStore
from clauz3.approvals.receipts import (
    ReceiptError,
    generate_keypair,
    receipt_asker,
    sign_receipt,
)
from clauz3.approvals.service import create_approval_app
from clauz3.prover import prove_text
from clauz3.runner import build_approval_request

ROOT = Path(__file__).resolve().parents[1]
EMAIL_ROOT = ROOT / "examples/email"
TRUSTED_ROOT = EMAIL_ROOT / "cz3tools/email/trusted"
LAYERS = (ApprovedLayer((TRUSTED_ROOT,), (EMAIL_ROOT,)),)
SUBMIT = "submission-token"
DECIDE = "decision-token"
DANA = {"kind": "member", "name": "Dana", "via": "Slack #ops"}
PROGRAM = (
    "from cz3tools.email.trusted.effects import send_email\n"
    "def main() -> None:\n"
    '    send_email("bob@example.com", "hi")\n'
)
# Members may send one internal email on their own; anyone else waits for a person.
POLICY = approval_policy_from_dict(
    {
        "imports": {"pol": "cz3tools.email.trusted.contracts"},
        "rules": [
            {
                "name": "members: one internal email",
                "decision": "auto_approved",
                "asker": ["member"],
                "when_proven": ["pol.only(['bob@example.com'])", "pol.at_most(1)"],
            }
        ],
    }
)


def _request(**extra: object) -> dict[str, object]:
    return {
        "program": PROGRAM,
        "target": "main",
        "trusted_roots": [str(TRUSTED_ROOT)],
        "import_roots": [str(EMAIL_ROOT)],
        **extra,
    }


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    signing, _verifying = generate_keypair()
    monkeypatch.setenv("CLAUZ3_APPROVAL_SIGNING_KEY", signing)
    app = create_approval_app(
        policy=POLICY,
        authorized_layers=LAYERS,
        auth_token=SUBMIT,
        decision_token=DECIDE,
        max_wait_seconds=0.2,
    )
    return TestClient(app)


def _set_asker(client: TestClient, asker: object, token: str = DECIDE) -> int:
    response = client.post(
        "/api/asker",
        json={"asker": asker},
        headers={"Authorization": f"Bearer {token}"},
    )
    return response.status_code


def _post_request(client: TestClient, request_id: str, **extra: object) -> int:
    response = client.post(
        "/api/requests",
        json=_request(request_id=request_id, **extra),
        headers={"Authorization": f"Bearer {SUBMIT}"},
    )
    return response.status_code


def _record(client: TestClient, request_id: str) -> dict[str, object]:
    response = client.get(
        f"/api/requests/{request_id}", headers={"Authorization": f"Bearer {DECIDE}"}
    )
    record: dict[str, object] = response.json()
    return record


def _submit(client: TestClient, request_id: str, **extra: object) -> dict[str, object]:
    response = client.post(
        "/api/requests",
        json=_request(request_id=request_id, **extra),
        headers={"Authorization": f"Bearer {SUBMIT}"},
    )
    if response.status_code == 503:  # pending for a person, timed out here
        response = client.get(
            f"/api/requests/{request_id}", headers={"Authorization": f"Bearer {DECIDE}"}
        )
        record: dict[str, object] = response.json()
        return record
    return {"approval": response.json()}


def test_only_the_approver_credential_sets_the_asker(client: TestClient) -> None:
    assert _set_asker(client, DANA, token=SUBMIT) == 401
    assert _set_asker(client, {"kind": "admin"}) == 400
    assert _set_asker(client, {"kind": "owner", "extra": 1}) == 400
    assert _set_asker(client, DANA) == 200


def test_a_members_request_carries_the_asker_into_policy_and_receipt(
    client: TestClient,
) -> None:
    assert _set_asker(client, DANA) == 200
    approval = _submit(client, "clr_member")["approval"]
    assert isinstance(approval, dict)
    assert approval["decision"] == "auto_approved"
    receipt = approval["receipt"]
    assert isinstance(receipt, str)
    assert receipt_asker(receipt) == DANA
    record = client.get(
        "/api/requests/clr_member", headers={"Authorization": f"Bearer {DECIDE}"}
    ).json()
    assert record["asker"] == DANA
    client.get(f"/ui/login?key={DECIDE}")
    page = client.get("/ui").text
    assert "Asked by Dana (member) via Slack #ops" in page


def test_a_submitted_asker_is_discarded(client: TestClient) -> None:
    # No host attestation: a program claiming to be a member gets no member rule.
    record = _submit(client, "clr_forged", asker={"kind": "member", "name": "Dana"})
    assert "asker" not in record
    assert record.get("status") == "pending"


def test_another_asker_kind_falls_through_to_a_person(client: TestClient) -> None:
    assert _set_asker(client, {"kind": "bot", "name": "Release"}) == 200
    record = _submit(client, "clr_bot")
    assert record["asker"] == {"kind": "bot", "name": "Release"}
    assert record.get("status") == "pending"
    assert _set_asker(client, None) == 200


def test_policy_rules_select_on_the_asker_kind() -> None:
    def decide(asker: object) -> object:
        request = _request(**({"asker": asker} if asker else {}))
        return evaluate_policy(POLICY, request, authorized_layers=LAYERS)

    assert decide(DANA) is not None
    assert decide({"kind": "owner"}) is None
    assert decide(None) is None


def test_a_rule_names_known_asker_kinds_only() -> None:
    with pytest.raises(ApprovalPolicyError, match="'asker' must be one or more of"):
        approval_policy_from_dict(
            {
                "rules": [
                    {
                        "name": "r",
                        "decision": "auto_approved",
                        "asker": "admin",
                        "when_proven": ["x()"],
                    }
                ]
            }
        )


def test_a_submitted_asker_never_replaces_the_attested_one(client: TestClient) -> None:
    # The host attests a bot; the program claims to be Dana, a member.
    assert _set_asker(client, {"kind": "bot"}) == 200
    record = _submit(client, "clr_forged_member", asker=DANA)
    assert record["asker"] == {"kind": "bot"}
    assert record.get("status") == "pending"


def test_a_resubmission_never_moves_to_a_later_asker(client: TestClient) -> None:
    # The bot's turn asks; it waits for a person. Then Dana's turn begins and
    # the same request is posted again: it must not be re-attributed to Dana
    # and auto-approved by the members' rule.
    assert _set_asker(client, {"kind": "bot"}) == 200
    assert _post_request(client, "clr_retry") == 503
    assert _set_asker(client, DANA) == 200
    assert _post_request(client, "clr_retry") == 409
    record = _record(client, "clr_retry")
    assert record["asker"] == {"kind": "bot"}
    assert record["status"] == "pending"
    assert "approval" not in record


def test_an_asker_change_during_verification_is_refused(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The host moves to Dana's turn while the bot's request is in flight,
    # after the service read the asker and before it records the request
    # (verification runs in that window, outside the lock).
    assert _set_asker(client, {"kind": "bot"}) == 200

    def switch_mid_request(payload: dict[str, object]) -> str:
        assert _set_asker(client, DANA) == 200
        return request_id_from_payload(payload)

    monkeypatch.setattr(service_module, "request_id_from_payload", switch_mid_request)
    assert _post_request(client, "clr_switch") == 409
    response = client.get(
        "/api/requests/clr_switch", headers={"Authorization": f"Bearer {DECIDE}"}
    )
    assert response.status_code == 404


def test_the_shared_token_cannot_set_the_asker() -> None:
    # Without a distinct approver credential the agent's token is the approver.
    app = create_approval_app(
        policy=POLICY, authorized_layers=LAYERS, auth_token=SUBMIT
    )
    assert _set_asker(TestClient(app), DANA, token=SUBMIT) == 403


def test_a_rule_with_an_unknown_key_is_refused() -> None:
    # A misspelled 'askers' would otherwise widen the rule to every request.
    with pytest.raises(ApprovalPolicyError, match="unknown keys: askers"):
        approval_policy_from_dict(
            {
                "rules": [
                    {
                        "name": "r",
                        "decision": "auto_approved",
                        "askers": ["member"],
                        "when_proven": ["x()"],
                    }
                ]
            }
        )


def test_a_receipt_names_only_an_asker_it_was_given() -> None:
    signing, _verifying = generate_keypair()
    # The mock path signs the runner's payload: a submitted asker is not bound.
    forged = sign_approval_receipt(
        signing_key_b64=signing,
        request_id="clr_mock",
        request_payload=_request(asker=DANA),
        decision=Decision.APPROVED_ONCE,
    )
    assert receipt_asker(forged) is None
    # A receipt minted before askers existed names none.
    legacy = sign_receipt(
        signing_key_b64=signing,
        request_id="clr_old",
        program_sha256="0" * 64,
        decision=Decision.APPROVED_ONCE,
        expires_at=0.0,
        nonce="n",
        consent_sha256="c",
    )
    assert receipt_asker(legacy) is None
    with pytest.raises(ReceiptError):
        receipt_asker("clz3r.!!!.sig")


@pytest.mark.parametrize(
    "module", [asker_module, policy_module, receipts_module], ids=lambda m: m.__name__
)
def test_doctests(module: ModuleType) -> None:
    result = doctest.testmod(module)
    assert result.failed == 0


def test_re_attesting_the_same_asker_never_fails_a_request_in_flight(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A host re-asserts the asker before each run; a parallel run's request
    # mid-verification must not be refused for it.
    assert _set_asker(client, {"kind": "bot"}) == 200

    def reassert_mid_request(payload: dict[str, object]) -> str:
        assert _set_asker(client, {"kind": "bot"}) == 200
        return request_id_from_payload(payload)

    monkeypatch.setattr(service_module, "request_id_from_payload", reassert_mid_request)
    assert _post_request(client, "clr_same") == 503
    assert _record(client, "clr_same")["asker"] == {"kind": "bot"}


@pytest.mark.parametrize("body", [{}, {"askr": DANA}, {"asker": DANA, "extra": 1}])
def test_the_asker_body_is_exact(client: TestClient, body: dict[str, object]) -> None:
    # A missing or misspelled key must not clear attribution silently.
    assert _set_asker(client, DANA) == 200
    response = client.post(
        "/api/asker", json=body, headers={"Authorization": f"Bearer {DECIDE}"}
    )
    assert response.status_code == 400
    assert _post_request(client, "clr_kept") == 200  # still Dana: auto-approved
    assert _record(client, "clr_kept")["asker"] == DANA


def test_a_decided_request_is_a_fresh_submission_for_another_asker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Profile mode. Request IDs are program hashes: Dana running the program
    # the bot ran is her own new submission, consulted as her, never the bot's
    # decision carried over. (Remembered rules are keyed by contract.)
    signing, _verifying = generate_keypair()
    monkeypatch.setenv("CLAUZ3_APPROVAL_SIGNING_KEY", signing)
    project = tmp_path / "project"
    shutil.copytree(EMAIL_ROOT / "cz3tools", project / "cz3tools")
    layer = ApprovedLayer((project / "cz3tools/email/trusted",), (project,))
    source = (
        "import clauz3\n"
        "from cz3tools.email.trusted import contracts as emails\n"
        "from cz3tools.email.trusted.effects import send_email\n\n"
        '@clauz3.guarantee(emails.only(["bob@example.com"]))\n'
        "def main() -> None:\n"
        '    send_email("bob@example.com", "hello")\n'
    )
    payload = build_approval_request(
        source=source,
        source_name="<test>",
        target="main",
        proofs=prove_text(
            source, trusted_roots=layer.trusted_roots, import_paths=layer.import_roots
        ),
        trusted_roots=layer.trusted_roots,
        import_roots=layer.import_roots,
    )
    api = TestClient(
        create_approval_app(
            profile=ProfileStore(tmp_path / "history.sqlite", project=project),
            authorized_layers=(layer,),
            auth_token=SUBMIT,
            decision_token=DECIDE,
            max_wait_seconds=0.01,
        )
    )
    submit = {"Authorization": f"Bearer {SUBMIT}"}
    assert _set_asker(api, {"kind": "bot"}) == 200
    assert api.post("/api/requests", json=payload, headers=submit).status_code == 503
    decided = api.post(
        f"/api/requests/{payload['request_id']}/decision",
        json={"decision": "approved_once", "remember": True},
        headers={"Authorization": f"Bearer {DECIDE}"},
    )
    assert decided.status_code == 200, decided.text
    # The same asker may run it again: the remembered rule approves it.
    again = api.post("/api/requests", json=payload, headers=submit)
    assert again.status_code == 200, again.text
    assert receipt_asker(again.json()["receipt"]) == {"kind": "bot"}
    assert _set_asker(api, DANA) == 200
    dana = api.post("/api/requests", json=payload, headers=submit)
    assert dana.status_code == 200, dana.text
    assert receipt_asker(dana.json()["receipt"]) == DANA
    assert dana.json()["receipt"] != again.json()["receipt"]
    assert _record(api, str(payload["request_id"]))["asker"] == DANA


def test_the_asker_is_whatever_is_set_when_a_request_arrives(
    client: TestClient,
) -> None:
    # Pinned: the asker is service state, not bound to the submitter. A stale
    # process from Dana's turn that submits after the host moved to the bot is
    # stamped bot; one that submits after the host cleared the asker is not
    # attested, so no asker-scoped rule applies. The host clears it when the
    # attested work ends (see "Who asked" in the approval-service docs).
    assert _set_asker(client, DANA) == 200
    assert _set_asker(client, {"kind": "bot"}) == 200
    assert _submit(client, "clr_stale_bot")["asker"] == {"kind": "bot"}
    assert _set_asker(client, None) == 200
    record = _submit(client, "clr_stale_cleared")
    assert "asker" not in record
    assert record.get("status") == "pending"


def test_another_asker_running_a_decided_program_is_evaluated_as_them(
    client: TestClient,
) -> None:
    # The same program gets the same request ID whoever asks. Once Dana's run
    # is decided, Eve's and the bot's runs of it are each evaluated afresh:
    # Eve is a member too (auto-approved, receipt names her), the bot is not
    # (it waits for a person) - never refused, never Dana's decision.
    assert _set_asker(client, DANA) == 200
    assert _post_request(client, "clr_shared") == 200
    eve = {"kind": "member", "name": "Eve", "via": "Linear"}
    assert _set_asker(client, eve) == 200
    approval = _submit(client, "clr_shared")["approval"]
    assert isinstance(approval, dict)
    assert approval["decision"] == "auto_approved"
    assert receipt_asker(str(approval["receipt"])) == eve
    assert _set_asker(client, {"kind": "bot"}) == 200
    record = _submit(client, "clr_shared")
    assert record["asker"] == {"kind": "bot"}
    assert record["status"] == "pending"


def test_an_asker_scoped_deny_rule_applies_to_an_unattested_request() -> None:
    # Bots may not email bob; anyone may otherwise. A request with no attested
    # asker (submitted after the host cleared it) must still meet the deny.
    policy = approval_policy_from_dict(
        {
            "imports": {"pol": "cz3tools.email.trusted.contracts"},
            "rules": [
                {
                    "name": "bots: no email to bob",
                    "decision": "auto_rejected",
                    "asker": ["bot"],
                    "unless_proven": ["pol.only(['nobody@example.com'])"],
                },
                {
                    "name": "anyone: one internal email",
                    "decision": "auto_approved",
                    "when_proven": ["pol.only(['bob@example.com'])", "pol.at_most(1)"],
                },
            ],
        }
    )

    def decide(asker: object) -> str | None:
        request = _request(**({"asker": asker} if asker else {}))
        decision = evaluate_policy(policy, request, authorized_layers=LAYERS)
        return None if decision is None else str(decision.decision)

    assert decide({"kind": "bot"}) == "auto_rejected"
    assert decide(None) == "auto_rejected"
    assert decide({"kind": "owner"}) == "auto_approved"


def test_profile_history_records_who_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The persisted history (GET /api/profile), which the workspace and profile
    # pages show, names the attested asker.
    signing, _verifying = generate_keypair()
    monkeypatch.setenv("CLAUZ3_APPROVAL_SIGNING_KEY", signing)
    project = tmp_path / "project"
    shutil.copytree(EMAIL_ROOT / "cz3tools", project / "cz3tools")
    layer = ApprovedLayer((project / "cz3tools/email/trusted",), (project,))
    api = TestClient(
        create_approval_app(
            profile=ProfileStore(tmp_path / "history.sqlite", project=project),
            authorized_layers=(layer,),
            auth_token=SUBMIT,
            decision_token=DECIDE,
            max_wait_seconds=0.01,
        )
    )
    payload = _request(
        request_id="clr_history",
        trusted_roots=[str(layer.trusted_roots[0])],
        import_roots=[str(project)],
    )
    assert _set_asker(api, DANA) == 200
    api.post(
        "/api/requests", json=payload, headers={"Authorization": f"Bearer {SUBMIT}"}
    )
    history = api.get(
        "/api/profile", headers={"Authorization": f"Bearer {DECIDE}"}
    ).json()["history"]
    assert [item["record"]["asker"] for item in history] == [DANA]


def test_a_waiter_never_takes_another_askers_fresh_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The bot's request waits for a person. A person rejects it; before the
    # bot's waiter re-reads the record, Dana's agent submits the same program
    # (same ID), which the members' rule auto-approves as hers. The bot's
    # waiter must not return Dana's approval for the program a person rejected.
    rejected = threading.Event()
    replaced = threading.Event()
    paused: list[bool] = []

    class Interleaving(threading.Condition):
        def wait(self, timeout: float | None = None) -> bool:
            woken = super().wait(timeout)
            # Only the bot's request waits here (Dana's is auto-approved).
            if rejected.is_set() and not paused:
                paused.append(True)
                # Let Dana's submission take the lock first, as it may.
                self.release()
                replaced.wait(60)
                self.acquire()
            return woken

    # Only the service's own condition interleaves (not the server's thread pool).
    monkeypatch.setattr(
        service_module, "threading", SimpleNamespace(Condition=Interleaving)
    )
    signing, _verifying = generate_keypair()
    monkeypatch.setenv("CLAUZ3_APPROVAL_SIGNING_KEY", signing)
    api = TestClient(
        create_approval_app(
            policy=POLICY,
            authorized_layers=LAYERS,
            auth_token=SUBMIT,
            decision_token=DECIDE,
            max_wait_seconds=10,
        )
    )
    decide = {"Authorization": f"Bearer {DECIDE}"}
    assert _set_asker(api, {"kind": "bot"}) == 200
    outcome: list[int] = []
    bot = threading.Thread(
        target=lambda: outcome.append(_post_request(api, "clr_race")), daemon=True
    )
    bot.start()
    for _ in range(100):
        if api.get("/api/requests/clr_race", headers=decide).status_code == 200:
            break
        time.sleep(0.05)
    assert _set_asker(api, DANA) == 200
    rejected.set()
    response = api.post(
        "/api/requests/clr_race/decision", json={"decision": "rejected"}, headers=decide
    )
    assert response.status_code == 200, response.text
    assert _post_request(api, "clr_race") == 200  # Dana's own: auto-approved
    replaced.set()
    bot.join(60)
    assert outcome == [409]


def test_another_askers_submission_still_meets_the_id_check(tmp_path: Path) -> None:
    # Profile mode: a decided request ID is reused only by the same program;
    # another asker cannot rebind the ID to a different one.
    project = tmp_path / "project"
    shutil.copytree(EMAIL_ROOT / "cz3tools", project / "cz3tools")
    layer = ApprovedLayer((project / "cz3tools/email/trusted",), (project,))
    api = TestClient(
        create_approval_app(
            profile=ProfileStore(tmp_path / "history.sqlite", project=project),
            authorized_layers=(layer,),
            auth_token=SUBMIT,
            decision_token=DECIDE,
            max_wait_seconds=0.01,
        )
    )
    roots = {
        "trusted_roots": [str(layer.trusted_roots[0])],
        "import_roots": [str(project)],
    }
    submit = {"Authorization": f"Bearer {SUBMIT}"}
    assert _set_asker(api, {"kind": "bot"}) == 200
    first = _request(request_id="clr_bound", **roots)
    assert api.post("/api/requests", json=first, headers=submit).status_code == 503
    assert (
        api.post(
            "/api/requests/clr_bound/decision",
            json={"decision": "rejected"},
            headers={"Authorization": f"Bearer {DECIDE}"},
        ).status_code
        == 200
    )
    assert _set_asker(api, DANA) == 200
    other = {**first, "program": PROGRAM.replace('"hi"', '"other"')}
    assert api.post("/api/requests", json=other, headers=submit).status_code == 409
