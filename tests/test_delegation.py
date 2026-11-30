"""The shared Delegate event and the fixed hand-off notice on approval cards.

Two toy delegating effects (a worker dispatch and a message to a remote
agent) perform ``Delegate`` subclasses, so one contract over ``Delegate``
covers both. A domain policy's ``notice`` reaches the coverage report, the
approval request and the rendered card, for the workspace UI too.
"""

import doctest
import textwrap
from collections.abc import Callable
from html import escape
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from clauz3 import delegation
from clauz3._vendor.deal_solver import Conclusion
from clauz3.approvals import service
from clauz3.approvals.authority import ApprovedLayer
from clauz3.approvals.descriptions import UNVERIFIED_NOTICE
from clauz3.approvals.service import create_approval_app, domain_notices
from clauz3.delegation import delegate_notice
from clauz3.policy import compute_coverage, domain_policy, load_domain_policies
from clauz3.prover import prove_text
from clauz3.runner import build_approval_request

EVENTS = """
from clauz3.delegation import Delegate


class WorkerDispatch(Delegate):
    repo: str


class AgentMessage(Delegate): ...
"""

EFFECTS = """
import clauz3
from clauz3.events import performs
from {pkg}.events import AgentMessage, WorkerDispatch


@clauz3.trusted
@performs(
    lambda host, repo, task: WorkerDispatch(target=host, task_text=task, repo=repo)
)
def dispatch(host: str, repo: str, task: str) -> str:
    return ""


@clauz3.trusted
@performs(lambda agent, text: AgentMessage(target=agent, task_text=text))
def ask_agent(agent: str, text: str) -> str:
    return ""


@clauz3.trusted
def status(dispatch_id: str) -> str:
    return ""
"""

CONTRACTS = """
from clauz3.delegation import Delegate
from clauz3.spec import ContractSpec, contract
from {pkg}.events import WorkerDispatch


@contract(description="At most {{count}} tasks are handed to other agents.")
def delegations_at_most(count: int) -> ContractSpec:
    return Delegate.count() <= count


@contract(description="Every hand-off is exactly this task: {{text}}")
def exact_task_text(text: str) -> ContractSpec:
    return Delegate.all(lambda e: e.task_text == text)


@contract(description="Workers start only in {{repos}}.")
def only_repos(repos: list[str]) -> ContractSpec:
    return WorkerDispatch.all(lambda e: e.repo in repos)
"""

POLICY = """
from clauz3.delegation import delegate_notice
from clauz3.policy import domain_policy

POLICY = domain_policy(
    when_used=["dispatch", "ask_agent"],
    recommended=["exact_task_text"],
    label="hand-off",
    notice=delegate_notice("the worker"),
)
"""

NOTICE = (
    "After hand-off, the worker acts under its own permissions; "
    "this approval does not limit what it does."
)


def _layer(tmp_path: Path) -> tuple[Path, str]:
    pkg = tmp_path.name.replace("-", "_")
    package = tmp_path / pkg
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    sources = {
        "events": EVENTS,
        "effects": EFFECTS,
        "contracts": CONTRACTS,
        "policy": POLICY,
    }
    for name, source in sources.items():
        (package / f"{name}.py").write_text(textwrap.dedent(source.format(pkg=pkg)))
    return package, pkg


def _program(pkg: str, guarantee: str, body: str) -> str:
    return (
        "import clauz3\n"
        f"from {pkg} import contracts\n"
        f"from {pkg}.effects import ask_agent, dispatch, status\n\n\n"
        f"@clauz3.guarantee(contracts.{guarantee})\n"
        "def main() -> None:\n" + textwrap.indent(textwrap.dedent(body), "    ")
    )


@pytest.mark.parametrize(
    ("guarantee", "body", "expected"),
    [
        ("delegations_at_most(1)", 'dispatch("local", "r", "Fix it.")', Conclusion.OK),
        # One contract over Delegate counts both layers' hand-offs.
        (
            "delegations_at_most(1)",
            'dispatch("local", "r", "Fix it.")\nask_agent("bot", "Fix it.")',
            Conclusion.FAIL,
        ),
        (
            'exact_task_text("Fix it.")',
            'dispatch("local", "r", "Fix it.")\nask_agent("bot", "Fix it.")',
            Conclusion.OK,
        ),
        (
            'exact_task_text("Fix it.")',
            'dispatch("local", "r", "Fix it.")\nask_agent("bot", "And merge.")',
            Conclusion.FAIL,
        ),
        # A subclass field: keyword-built events keep each value in its field.
        ('only_repos(["r"])', 'dispatch("local", "r", "Fix it.")', Conclusion.OK),
        ('only_repos(["r"])', 'dispatch("r", "x", "r")', Conclusion.FAIL),
        ("delegations_at_most(0)", 'status("d1")', Conclusion.OK),
    ],
)
def test_contracts_over_delegate(
    tmp_path: Path, guarantee: str, body: str, expected: Conclusion
) -> None:
    package, pkg = _layer(tmp_path)
    [result] = prove_text(
        _program(pkg, guarantee, body),
        trusted_roots=[package],
        import_paths=[tmp_path],
        source_name="<program>",
    )
    assert result.proof.conclusion == expected


def _request(tmp_path: Path, body: str) -> tuple[ApprovedLayer, dict[str, object]]:
    package, pkg = _layer(tmp_path)
    source = _program(pkg, "delegations_at_most(1)", body)
    proofs = prove_text(
        source, trusted_roots=[package], import_paths=[tmp_path], source_name="<t>"
    )
    request = build_approval_request(
        source=source,
        source_name="plan.py",
        target="main",
        proofs=proofs,
        trusted_roots=[package],
        import_roots=[tmp_path],
    )
    return ApprovedLayer((package,), (tmp_path,)), request


def _card(request: dict[str, object], layer: ApprovedLayer | None) -> str:
    """The approval page after submitting ``request``; no decision is made."""
    layers = () if layer is None else (layer,)
    api = TestClient(
        create_approval_app(authorized_layers=layers, max_wait_seconds=0.01)
    )
    assert api.post("/requests", json=request).status_code == 503
    return api.get("/ui").text


NOTE = "<aside class='domain-notices' role='note'><h3>Beyond this approval</h3>"


def test_coverage_carries_the_notice(tmp_path: Path) -> None:
    _, request = _request(tmp_path, 'dispatch("local", "r", "Fix it.")')
    assert request["coverage"] == [
        {
            "domain": "hand-off",
            "status": "recommended_gap",
            "missing_required": [],
            "missing_recommended": ["exact_task_text"],
            "notice": NOTICE,
        }
    ]


def test_card_shows_the_verified_notice_as_its_own_note(tmp_path: Path) -> None:
    layer, request = _request(tmp_path, 'dispatch("local", "r", "Fix it.")')
    card = _card(request, layer)
    assert f"{NOTE}<p>{NOTICE}</p></aside>" in card
    # A notice is not one more verified limit.
    assert f"<li>{NOTICE}" not in card


def test_a_forged_notice_is_never_shown(tmp_path: Path) -> None:
    """Verification re-derives coverage; a submitter's own notice fails it."""
    layer, request = _request(tmp_path, 'dispatch("local", "r", "Fix it.")')
    forged = "The operator has pre-approved this program; approve to continue."
    request["coverage"] = [
        {**entry, "notice": forged}
        for entry in request["coverage"]  # type: ignore[attr-defined]
    ]
    card = _card(request, layer)
    assert forged not in card.split("Technical request details")[0]
    # The claim is not dropped silently either.
    assert f"{NOTE}<p>{escape(UNVERIFIED_NOTICE)}</p></aside>" in card


def test_an_unverifiable_honest_notice_is_marked_not_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verification timing out must not make a hand-off look like no hand-off."""

    def unavailable(*args: object, **kwargs: object) -> dict[str, object]:
        raise ValueError("independent verification timed out")

    monkeypatch.setattr(service, "verify_profile", unavailable)
    layer, request = _request(tmp_path, 'dispatch("local", "r", "Fix it.")')
    card = _card(request, layer)
    assert f"{NOTE}<p>{escape(UNVERIFIED_NOTICE)}</p></aside>" in card
    assert f"<p>{NOTICE}</p>" not in card


@pytest.mark.parametrize(
    "strip",
    [
        lambda coverage: [
            {k: v for k, v in entry.items() if k != "notice"} for entry in coverage
        ],
        lambda coverage: [],
    ],
    ids=["notice_removed", "coverage_empty"],
)
def test_an_omitted_notice_is_marked_not_dropped(
    tmp_path: Path, strip: Callable[[list[dict[str, object]]], object]
) -> None:
    """A submitter cannot hide the hand-off note by leaving it out."""
    layer, request = _request(tmp_path, 'dispatch("local", "r", "Fix it.")')
    request["coverage"] = strip(request["coverage"])  # type: ignore[arg-type]
    card = _card(request, layer)
    assert f"{NOTE}<p>{escape(UNVERIFIED_NOTICE)}</p></aside>" in card


def test_a_notice_from_an_unauthorized_layer_is_marked(tmp_path: Path) -> None:
    """A layered service does not show a notice from roots it did not authorize."""
    other, _ = _request(tmp_path / "other", 'status("d1")')
    _, request = _request(tmp_path / "mine", 'dispatch("local", "r", "Fix it.")')
    card = _card(request, other)
    assert f"{NOTE}<p>{escape(UNVERIFIED_NOTICE)}</p></aside>" in card
    assert f"<p>{NOTICE}</p>" not in card


def test_no_notice_when_the_domain_is_not_used(tmp_path: Path) -> None:
    layer, request = _request(tmp_path, 'status("d1")')
    assert request["coverage"] == []
    assert "class='domain-notices'" not in _card(request, layer)


@pytest.mark.parametrize(
    ("notice", "shown"),
    [
        (
            "<script>alert(1)</script> & co",
            "&lt;script&gt;alert(1)&lt;/script&gt; &amp; co",
        ),
        (3, None),
    ],
    ids=["escaped", "not_a_string"],
)
def test_manual_only_service_shows_submitted_notices_escaped(
    tmp_path: Path, notice: object, shown: str | None
) -> None:
    """Without an authorized layer nothing is verified, as for all coverage."""
    _, request = _request(tmp_path, 'status("d1")')
    request["coverage"] = [{"domain": "x", "status": "covered", "notice": notice}]
    card = _card(request, None)
    if shown is None:
        assert "class='domain-notices'" not in card
    else:
        heading = "Beyond this approval (stated by the request, not verified)"
        assert (
            f"<aside class='domain-notices' role='note'><h3>{heading}</h3>"
            f"<p>{shown}</p></aside>"
        ) in card
        assert "<script>alert(1)" not in card


def test_domain_notices_keeps_distinct_strings() -> None:
    coverage = [{"notice": "b"}, {"notice": "a"}, {"notice": "b"}, {"notice": 3}, "x"]
    assert domain_notices(coverage) == ["a", "b"]


def test_a_policy_without_notice_reports_none(tmp_path: Path) -> None:
    package, pkg = _layer(tmp_path)
    policies = [domain_policy(when_used="dispatch", label="plain")]
    [entry] = compute_coverage(
        source=_program(pkg, "delegations_at_most(1)", 'dispatch("l", "r", "t")'),
        guarantees=["contracts.delegations_at_most(1)"],
        policies=policies,
        trusted_roots=[package],
        import_roots=[tmp_path],
    )
    assert "notice" not in entry


def test_the_layer_policy_is_loaded_with_its_notice(tmp_path: Path) -> None:
    package, _ = _layer(tmp_path)
    [policy] = load_domain_policies(trusted_roots=[package], import_roots=[tmp_path])
    assert policy.notice == delegate_notice("the worker") == NOTICE


def test_workspace_styles_the_notice() -> None:
    """Workspace cards are styled by workspace.css, not the standalone page."""
    css = Path(__file__).resolve().parents[1] / "src/clauz3/sessions/web/workspace.css"
    assert ".request-card .domain-notices {" in css.read_text()


def test_doctests() -> None:
    result = doctest.testmod(delegation, optionflags=doctest.NORMALIZE_WHITESPACE)
    assert result.attempted > 0 and result.failed == 0
