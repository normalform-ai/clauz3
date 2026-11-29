"""stdlib:orca effect bodies, run against a mocked ``orca`` CLI.

The fake ``orca`` on ``PATH`` records each call (argv and stdin) and answers
from canned JSON, so no test reaches a real Orca. Proof behaviour is pinned
by the case table in ``test_stdlib_case_conclusions.py``; this checks what
the bodies actually run, and the run-time refusals a proof cannot see.
"""

import doctest
import importlib
import json
import os
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import deal
import pytest

from clauz3 import delegation
from clauz3.policy import compute_coverage, load_domain_policies

ORCA_ROOT = Path(__file__).resolve().parents[1] / "src/clauz3/stdlib/orca"
TRUSTED = ORCA_ROOT / "cz3tools/orca/trusted"

FAKE_ORCA = f"""#!{sys.executable}
import json, os, sys
calls = os.environ["FAKE_ORCA_CALLS"]
argv = sys.argv[1:]
stdin = None if sys.stdin.isatty() else sys.stdin.read()
with open(calls, "a") as handle:
    handle.write(json.dumps({{"argv": argv, "stdin": stdin}}) + "\\n")
replies = json.load(open(os.environ["FAKE_ORCA_REPLIES"]))
key = " ".join(argv[:2])
if key not in replies:
    print(json.dumps({{"ok": False, "error": {{"code": "unmocked", "message": key}}}}))
    sys.exit(1)
print(json.dumps(replies[key]))
"""

DISPATCH = {
    "id": "ctx_123",
    "task_id": "task_abc",
    "run_id": "run_1",
    "assignee_handle": "term_worker",
    "assignee_orca_session_id": "worker-session",
    "creator_handle": None,
    "creator_orca_session_id": "coord-session",
}


def _message(
    id: str, sender: str, kind: str = "status", **payload: str
) -> dict[str, str]:
    return {
        "id": id,
        "from_handle": sender,
        "to_handle": "dispatch:ctx_123",
        "type": kind,
        "subject": f"subject {id}",
        "body": f"body {id}",
        "payload": json.dumps(payload),
        "created_at": "2026-11-28T00:00:00Z",
    }


REPLIES = {
    "orchestration dispatch-show": {
        "ok": True,
        "result": {"dispatch": DISPATCH, "preamble": "You are a worker.\nTASK: fix"},
    },
    "orchestration worker-start": {
        "ok": True,
        "result": {"taskId": "task_new", "dispatchId": "ctx_new", "runId": "run_9"},
    },
    "orchestration worker-show": {
        "ok": True,
        "result": {"dispatchId": "ctx_123", "runId": "run_1", "state": "ready"},
    },
    "orchestration worker-read": {"ok": True, "result": {"rows": ["hello"]}},
    "orchestration inbox": {
        "ok": True,
        "result": {
            "messages": [
                _message("msg_coord", "orca_session_id:coord-session"),
                _message("msg_run", "run:run_1"),
                _message("msg_peer", "term_other_worker"),
                _message(
                    "msg_done",
                    "term_worker",
                    "worker_done",
                    dispatchId="ctx_123",
                    outcome="succeeded",
                ),
                _message(
                    "msg_done_other",
                    "term_x",
                    "worker_done",
                    dispatchId="ctx_999",
                    outcome="failed",
                ),
            ]
        },
    },
    "orchestration send": {"ok": True, "result": {"id": "msg_sent"}},
    "orchestration ask": {"ok": True, "result": {"id": "msg_q"}},
    "orchestration reply": {"ok": True, "result": {"id": "msg_r"}},
    "orchestration deny": {"ok": True, "result": {"denied": True}},
}


class FakeOrca:
    def __init__(self, calls: Path) -> None:
        self.path = calls

    @property
    def calls(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text().splitlines()]

    @property
    def argvs(self) -> list[list[str]]:
        return [call["argv"] for call in self.calls]


@pytest.fixture
def fake_orca(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeOrca:
    """A mocked ``orca`` first on ``PATH``, inside worker ``worker-session``."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "orca"
    script.write_text(FAKE_ORCA)
    script.chmod(0o755)
    replies = tmp_path / "replies.json"
    replies.write_text(json.dumps(REPLIES))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_ORCA_CALLS", str(tmp_path / "calls.jsonl"))
    monkeypatch.setenv("FAKE_ORCA_REPLIES", str(replies))
    monkeypatch.setenv("ORCA_AGENT_SESSION_ID", "worker-session")
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_worker")
    assert shutil.which("orca") == str(script)
    return FakeOrca(tmp_path / "calls.jsonl")


@pytest.fixture
def effects(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(ORCA_ROOT))
    module = importlib.import_module("cz3tools.orca.trusted.effects")

    assert Path(module.__file__ or "").parent == TRUSTED
    return module


def test_dispatch_sends_spec_on_stdin(effects: ModuleType, fake_orca: FakeOrca) -> None:
    receipt = effects.dispatch(
        "local", "name:clauz3", "claude", "new-child", "--fix the flaky test"
    )
    assert json.loads(receipt)["result"]["dispatchId"] == "ctx_new"
    [call] = fake_orca.calls
    assert call["argv"] == [
        "orchestration",
        "worker-start",
        "--spec-file",
        "-",
        "--agent",
        "claude",
        "--repo",
        "name:clauz3",
        "--worktree",
        "new-child",
        "--json",
    ]
    # A spec that looks like a flag reaches Orca as text, never as argv.
    assert call["stdin"] == "--fix the flaky test"


def test_dispatch_to_remote_host_uses_on(
    effects: ModuleType, fake_orca: FakeOrca
) -> None:
    effects.dispatch("lab-box", "id:abc", "codex", "new-top-level", "Fix it.")
    [argv] = fake_orca.argvs
    assert argv[argv.index("--on") + 1] == "lab-box"
    assert "--wait" not in argv


@pytest.fixture(params=["deal-on", "deal-off"])
def contracts_checked(request: pytest.FixtureRequest) -> object:
    """Run once with Deal's run-time checks and once without: bodies re-check."""
    if request.param == "deal-off":
        deal.disable(warn=False)
        request.addfinalizer(deal.enable)
    return request.param


@pytest.mark.parametrize(
    "host,repo,agent,placement",
    [
        ("local", "name:clauz3", "claude", "current"),
        ("--environment", "name:clauz3", "claude", "new-child"),
        ("local", "name:clauz3 --on x", "claude", "new-child"),
        ("local", "name:clauz3", "", "new-child"),
    ],
)
def test_dispatch_refuses_unsafe_arguments(
    effects: ModuleType,
    fake_orca: FakeOrca,
    contracts_checked: object,
    host: str,
    repo: str,
    agent: str,
    placement: str,
) -> None:
    with pytest.raises((ValueError, deal.PreContractError)):
        effects.dispatch(host, repo, agent, placement, "Fix it.")
    assert fake_orca.calls == []


def test_status_and_output_are_read_only_calls(
    effects: ModuleType, fake_orca: FakeOrca
) -> None:
    effects.status("ctx_123")
    effects.read_output("ctx_123", 20)
    assert fake_orca.argvs == [
        ["orchestration", "worker-show", "--dispatch", "ctx_123", "--json"],
        [
            "orchestration",
            "worker-read",
            "--dispatch",
            "ctx_123",
            "--limit",
            "20",
            "--json",
        ],
    ]


def test_read_result_keeps_this_workers_done_mail(
    effects: ModuleType, fake_orca: FakeOrca
) -> None:
    done = json.loads(effects.read_result("ctx_123"))
    assert [(m["id"], m["outcome"]) for m in done] == [("msg_done", "succeeded")]
    inbox = fake_orca.argvs[1]
    assert inbox[:4] == ["orchestration", "inbox", "--run", "run_1"]
    # A watcher must never consume the coordinator's mail.
    assert all(argv[1] != "check" for argv in fake_orca.argvs)


def test_deny_prompt(effects: ModuleType, fake_orca: FakeOrca) -> None:
    effects.deny_prompt("ctx_123", "apr_1", "submit this through clauz3 run")
    [argv] = fake_orca.argvs
    assert argv[:2] == ["orchestration", "deny"]
    assert argv[argv.index("--reason") + 1] == "submit this through clauz3 run"


def test_worker_done_goes_to_own_coordinator(
    effects: ModuleType, fake_orca: FakeOrca
) -> None:
    effects.worker_done(
        "task_abc", "ctx_123", "succeeded", "Fixed it", "-- committed abc123"
    )
    show, send = fake_orca.calls
    assert show["argv"][:4] == ["orchestration", "dispatch-show", "--task", "task_abc"]
    assert send["argv"] == [
        "orchestration",
        "send",
        "--from",
        "orca_session_id:worker-session",
        "--type",
        "worker_done",
        "--subject",
        "Fixed it",
        "--body-file",
        "-",
        "--task-id",
        "task_abc",
        "--dispatch-id",
        "ctx_123",
        "--outcome",
        "succeeded",
        "--json",
    ]
    assert send["stdin"] == "-- committed abc123"
    assert "--to" not in send["argv"]


def test_report_and_ask(effects: ModuleType, fake_orca: FakeOrca) -> None:
    effects.report_to_coordinator(
        "task_abc", "ctx_123", "escalation", "Stuck", "Need a database."
    )
    effects.ask_coordinator("task_abc", "ctx_123", "Should I update the docs?")
    send, ask = (argv for argv in fake_orca.argvs if argv[1] in ("send", "ask"))
    assert send[send.index("--type") + 1] == "escalation"
    assert "--outcome" not in send
    assert ask == [
        "orchestration",
        "ask",
        "--from",
        "orca_session_id:worker-session",
        "--question",
        "Should I update the docs?",
        "--json",
    ]


@pytest.mark.parametrize("message_id", ["msg_coord", "msg_run"])
def test_reply_to_coordinator(
    effects: ModuleType, fake_orca: FakeOrca, message_id: str
) -> None:
    effects.reply_to_coordinator("task_abc", "ctx_123", message_id, "Yes.")
    last = fake_orca.calls[-1]
    assert last["argv"][:2] == ["orchestration", "reply"]
    assert last["argv"][last["argv"].index("--id") + 1] == message_id
    assert last["stdin"] == "Yes."


@pytest.mark.parametrize(
    "message_id,reason",
    [("msg_peer", "not from this task's coordinator"), ("msg_gone", "not in this")],
)
def test_reply_refuses_other_senders(
    effects: ModuleType, fake_orca: FakeOrca, message_id: str, reason: str
) -> None:
    with pytest.raises(ValueError, match=reason):
        effects.reply_to_coordinator("task_abc", "ctx_123", message_id, "Yes.")
    assert all(argv[1] != "reply" for argv in fake_orca.argvs)


ProtocolCall = Callable[[ModuleType, str], object]


PROTOCOL_CALLS: dict[str, ProtocolCall] = {
    "worker_done": lambda m, d: m.worker_done("task_abc", d, "failed", "x", "y"),
    "report": lambda m, d: m.report_to_coordinator("task_abc", d, "status", "x", "y"),
    "ask": lambda m, d: m.ask_coordinator("task_abc", d, "x?"),
    "reply": lambda m, d: m.reply_to_coordinator("task_abc", d, "msg_run", "y"),
    "read_task": lambda m, d: m.read_task("task_abc", d),
}


@pytest.mark.parametrize("name", PROTOCOL_CALLS)
def test_protocol_refuses_another_dispatch(
    effects: ModuleType, fake_orca: FakeOrca, name: str
) -> None:
    with pytest.raises(ValueError, match="is not task"):
        PROTOCOL_CALLS[name](effects, "ctx_9")
    assert [argv[1] for argv in fake_orca.argvs] == ["dispatch-show"]


@pytest.mark.parametrize("name", PROTOCOL_CALLS)
def test_protocol_refuses_another_workers_task(
    effects: ModuleType,
    fake_orca: FakeOrca,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    # ctx_123 is the task's dispatch, but it is assigned to another worker.
    monkeypatch.setenv("ORCA_AGENT_SESSION_ID", "someone-else")
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_someone_else")
    with pytest.raises(ValueError, match="not assigned to this worker"):
        PROTOCOL_CALLS[name](effects, "ctx_123")
    assert [argv[1] for argv in fake_orca.argvs] == ["dispatch-show"]


def test_protocol_outside_orca_is_refused(
    effects: ModuleType, fake_orca: FakeOrca, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORCA_AGENT_SESSION_ID")
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_worker")
    effects.worker_done("task_abc", "ctx_123", "failed", "x", "y")
    assert fake_orca.argvs[-1][3] == "term_worker"
    monkeypatch.delenv("ORCA_TERMINAL_HANDLE")
    with pytest.raises(ValueError, match="not assigned"):
        effects.worker_done("task_abc", "ctx_123", "failed", "x", "y")


def test_read_task_returns_preamble(effects: ModuleType, fake_orca: FakeOrca) -> None:
    assert effects.read_task("task_abc", "ctx_123").endswith("TASK: fix")
    assert fake_orca.argvs[-1][-2:] == ["--preamble", "--json"]


def test_orca_refusal_raises(
    effects: ModuleType, fake_orca: FakeOrca, tmp_path: Path
) -> None:
    replies = dict(REPLIES)
    replies["orchestration dispatch-show"] = {"ok": False, "error": {"code": "x"}}
    (tmp_path / "replies.json").write_text(json.dumps(replies))
    with pytest.raises(RuntimeError, match="orca refused"):
        effects.read_task("task_abc", "ctx_123")


def test_no_tool_approves_or_resolves_gates() -> None:
    """The layer must never answer a worker's permission prompt for it."""
    source = (TRUSTED / "effects.py").read_text()
    for verb in ('"approve"', '"gate-resolve"', '"reset"', '"terminal"', '"check"'):
        assert verb not in source


def test_dispatch_coverage_carries_the_delegate_line() -> None:
    program = (ORCA_ROOT / "tests/cases/dispatch_bounded_pass.py").read_text()
    policies = load_domain_policies(trusted_roots=[TRUSTED], import_roots=[ORCA_ROOT])
    [entry] = compute_coverage(
        source=program,
        guarantees=['orca.only_hosts(["local"])'],
        policies=policies,
        trusted_roots=[TRUSTED],
        import_roots=[ORCA_ROOT],
    )
    assert entry["domain"] == "Orca hand-off"
    assert entry["status"] == "recommended_gap"
    assert entry["notice"] == (
        "After hand-off, the Orca worker acts under its own permissions; "
        "this approval does not limit what it does."
    )


def test_protocol_program_has_no_delegate_line() -> None:
    program = (ORCA_ROOT / "tests/cases/only_to_coordinator_pass.py").read_text()
    policies = load_domain_policies(trusted_roots=[TRUSTED], import_roots=[ORCA_ROOT])
    assert (
        compute_coverage(
            source=program,
            guarantees=["orca.only_to_coordinator()"],
            policies=policies,
            trusted_roots=[TRUSTED],
            import_roots=[ORCA_ROOT],
        )
        == []
    )


def test_doctests(effects: ModuleType) -> None:
    for module in (effects, delegation):
        result = doctest.testmod(module, optionflags=doctest.NORMALIZE_WHITESPACE)
        assert result.attempted > 0 and result.failed == 0, module.__name__


BAD_PROTOCOL_CALLS: dict[str, ProtocolCall] = {
    "flag_task_id": lambda m, d: m.worker_done("--to", d, "failed", "x", "y"),
    "flag_dispatch_id": lambda m, d: m.read_task("task_abc", "--all"),
    "empty_summary": lambda m, d: m.worker_done("task_abc", d, "failed", "x", ""),
    "empty_body": lambda m, d: m.report_to_coordinator(
        "task_abc", d, "status", "x", ""
    ),
    "flag_question": lambda m, d: m.ask_coordinator("task_abc", d, "--wait"),
    "flag_message_id": lambda m, d: m.reply_to_coordinator("task_abc", d, "--id", "y"),
    "empty_reply": lambda m, d: m.reply_to_coordinator("task_abc", d, "msg_run", ""),
}


@pytest.mark.parametrize("name", BAD_PROTOCOL_CALLS)
def test_protocol_bodies_recheck_preconditions(
    effects: ModuleType, fake_orca: FakeOrca, contracts_checked: object, name: str
) -> None:
    """Refused before any orca call, with or without Deal's run-time checks."""
    with pytest.raises((ValueError, deal.PreContractError)):
        BAD_PROTOCOL_CALLS[name](effects, "ctx_123")
    assert fake_orca.calls == []


def test_read_result_without_a_run_is_refused(
    effects: ModuleType, fake_orca: FakeOrca, tmp_path: Path
) -> None:
    replies = dict(REPLIES)
    replies["orchestration worker-show"] = {"ok": True, "result": {"state": "ready"}}
    (tmp_path / "replies.json").write_text(json.dumps(replies))
    with pytest.raises(RuntimeError, match="no Run"):
        effects.read_result("ctx_123")


def test_read_result_accepts_an_object_payload(
    effects: ModuleType, fake_orca: FakeOrca, tmp_path: Path
) -> None:
    payload = {"dispatchId": "ctx_123", "outcome": "failed"}
    message = {**_message("msg_obj", "term_worker", "worker_done"), "payload": payload}
    replies = dict(REPLIES)
    replies["orchestration inbox"] = {"ok": True, "result": {"messages": [message]}}
    (tmp_path / "replies.json").write_text(json.dumps(replies))
    done = json.loads(effects.read_result("ctx_123"))
    assert [(m["id"], m["outcome"]) for m in done] == [("msg_obj", "failed")]
