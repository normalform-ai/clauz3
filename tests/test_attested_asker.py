"""C3: the session host attests who asked; programs and agents cannot.

The host sets the asker with its approver credential; each new request carries
it as a service-set field, policy rules select on its kind, and the signed
receipt names it.
"""

import doctest
from pathlib import Path
from types import ModuleType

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
from clauz3.approvals.receipts import (
    ReceiptError,
    generate_keypair,
    receipt_asker,
    sign_receipt,
)
from clauz3.approvals.service import create_approval_app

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
    assert _record(client, "clr_switch").get("status") != "auto_approved"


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
