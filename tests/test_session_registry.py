"""The session registry: several conversations, one per session key."""

from __future__ import annotations

import asyncio
import sys
import time
from collections.abc import Callable, Coroutine, Mapping
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from starlette.websockets import WebSocket

from clauz3.approvals.decisions import Decision
from clauz3.sessions.bridges import BRIDGES_ENV, DEFAULT_SESSION, BridgeHost
from clauz3.sessions.chat import (
    NO_SHARED_LIBRARIES,
    SESSIONS_HOLD_LIBRARIES,
    ChatConfig,
    Conversation,
    SessionManager,
)

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "tests/fixtures/workspace_agent.py"


def run(check: Callable[[], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(check())


@pytest.fixture
def config(tmp_path: Path) -> ChatConfig:
    project = tmp_path / "project"
    project.mkdir()
    return ChatConfig(
        command=[sys.executable, str(AGENT)],
        cwd=str(project),
        bridge=[sys.executable, "-P", "-m", "clauz3.sessions.tools", str(project)],
        runner_env={},
        status_file=str(tmp_path / "state" / "runs.json"),
    )


def no_requests() -> list[dict[str, Any]]:
    return []


def no_decision(
    request_id: str, decision: Decision, /, *, shown: Mapping[str, object]
) -> dict[str, Any]:
    raise AssertionError("no decision expected")


def manager(config: ChatConfig) -> SessionManager:
    return SessionManager(
        FastAPI(),
        config,
        list_approval_requests=no_requests,
        decide_approval_request=no_decision,
    )


def live(bridge: BridgeHost) -> Conversation:
    """The host's conversation, which in this server is a ``Conversation``."""
    return cast(Conversation, bridge.conversation())


def host(sessions: SessionManager) -> BridgeHost:
    return sessions.bridge_host(no_requests, no_decision)


class Agent:
    """Stands in for a conversation's agent: each turn waits for the test."""

    def __init__(self, conversation: Conversation) -> None:
        self.turns: list[asyncio.Future[dict[str, Any]]] = []
        conversation.session_id = "fixture"
        cast(Any, conversation).call = self.call

    async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        turn: asyncio.Future[dict[str, Any]] = (
            asyncio.get_running_loop().create_future()
        )
        self.turns.append(turn)
        return await turn

    async def finish(self) -> None:
        await asyncio.sleep(0)  # Let the turn reach the agent.
        self.turns[-1].set_result({"stopReason": "end_turn"})
        for _ in range(5):
            await asyncio.sleep(0)


def test_the_browser_session_is_the_default(config: ChatConfig) -> None:
    sessions = manager(config)
    bridge = host(sessions)
    assert list(sessions.sessions) == [DEFAULT_SESSION]
    assert bridge.key == DEFAULT_SESSION
    assert bridge.session(DEFAULT_SESSION) is bridge
    assert live(bridge) is sessions.conversation
    # Nothing but the browser's session exists until a bridge opens one.
    assert list(sessions.sessions) == [DEFAULT_SESSION]


def test_a_host_without_a_registry_holds_one_session() -> None:
    async def start() -> None:
        return None

    single = BridgeHost(
        conversation=lambda: cast(Any, None),
        start_conversation=start,
        new_conversation=start,
        list_requests=no_requests,
        decide=no_decision,
    )
    with pytest.raises(ValueError, match="only one session"):
        single.session("slack:T1/C1")


def test_opening_a_session_does_not_start_its_agent(config: ChatConfig) -> None:
    async def check() -> None:
        sessions = manager(config)
        sessions.open()
        try:
            bridge = host(sessions)
            slack = bridge.session("slack:T1/C1")
            assert slack.key == "slack:T1/C1"
            # The same key is the same host, so one queue follows the session.
            assert bridge.session("slack:T1/C1") is slack
            assert slack.session(DEFAULT_SESSION) is bridge
            conversation = live(slack)
            assert conversation is not sessions.conversation
            assert conversation.process is None and not conversation.closed
            assert slack.events in conversation.observers
            assert bridge.events not in conversation.observers
            assert conversation.config.prompt is None
            # Its runs have their own status file.
            assert conversation.config.status_file != config.status_file
        finally:
            await sessions.shutdown()

    run(check)


@pytest.mark.parametrize("key", ["", "   ", "k" * 257])
def test_a_session_key_is_checked(config: ChatConfig, key: str) -> None:
    sessions = manager(config)
    with pytest.raises(ValueError, match="session key"):
        host(sessions).session(key)
    assert list(sessions.sessions) == [DEFAULT_SESSION]


def test_two_sessions_run_at_once_and_new_leaves_the_other(config: ChatConfig) -> None:
    async def check() -> None:
        sessions = manager(config)
        sessions.open()
        try:
            bridge = host(sessions)
            first, second = bridge.session("a"), bridge.session("b")
            await first.start_conversation()
            await second.start_conversation()
            a, b = live(first), live(second)
            assert a.session_id and b.session_id
            assert a.process and b.process and a.process.pid != b.process.pid
            assert a.identifier != b.identifier
            # The browser's session is untouched by either.
            assert sessions.conversation.process is None

            await first.new_conversation()
            assert a.closed
            assert live(first) is not a
            assert live(first).session_id
            assert not b.closed and b.process and b.process.returncode is None
            assert live(second) is b
            # The fresh conversation is still followed by the same queue.
            assert first.events in live(first).observers
        finally:
            await sessions.shutdown()
        assert all(s.conversation.closed for s in sessions.sessions.values())

    run(check)


def test_each_session_publishes_to_its_own_bridges(config: ChatConfig) -> None:
    sessions = manager(config)
    bridge = host(sessions)
    sessions.bridge_events.append(bridge.events)
    sessions.observe(sessions.conversation)
    other = bridge.session("slack:T1/C1")
    live(other).changed()
    assert other.events.get_nowait()["method"] == "clauz3/state"
    assert bridge.events.empty()
    sessions.conversation.changed()
    assert bridge.events.get_nowait()["method"] == "clauz3/state"
    assert other.events.empty()


def test_each_session_has_its_own_mailbox(config: ChatConfig) -> None:
    async def check() -> None:
        sessions = manager(config)
        bridge = host(sessions)
        a = live(bridge.session("a"))
        b = live(bridge.session("b"))
        agent_a, agent_b = Agent(a), Agent(b)
        assert a.submit("first in a")["position"] == 0
        assert a.submit("second in a")["position"] == 1
        # Sessions share the workspace, so b waits while a's turn runs; its
        # message queues and never bounces.
        assert b.submit("first in b")["position"] == 1
        assert [i["text"] for i in a.queue] == ["second in a"]
        assert [i["text"] for i in b.queue] == ["first in b"]
        assert agent_b.turns == []
        # The state says which session it waits for.
        assert b.state()["waitingFor"] == "a"
        assert a.state()["waitingFor"] == ""
        # Clearing one mailbox leaves the other.
        assert a.clear_queue() == 1
        assert [i["text"] for i in b.queue] == ["first in b"]
        await agent_a.finish()
        b.advance()
        await asyncio.sleep(0)
        assert b.queue == [] and b.busy and len(agent_b.turns) == 1
        # Now a waits for b.
        assert a.submit("third in a")["position"] == 1
        await agent_b.finish()
        a.advance()
        await asyncio.sleep(0)
        assert a.busy and len(agent_a.turns) == 2
        await agent_a.finish()

    run(check)


def test_stop_acts_at_once_on_a_session_with_a_queue(config: ChatConfig) -> None:
    async def check() -> None:
        sessions = manager(config)
        a = live(host(sessions).session("a"))
        Agent(a)
        a.submit("running")
        a.submit("queued")
        await a.close()  # Stop never waits behind the queue.
        assert a.closed and [i["text"] for i in a.queue] == ["queued"]
        # A stopped session no longer holds the others back.
        assert not sessions.waiting(sessions.conversation)

    run(check)


def test_the_cap_refuses_another_agent(config: ChatConfig) -> None:
    async def check() -> None:
        sessions = manager(config.model_copy(update={"max_sessions": 1}))
        sessions.open()
        try:
            bridge = host(sessions)
            first, second = bridge.session("a"), bridge.session("b")
            await first.start_conversation()
            assert live(first).session_id
            await second.start_conversation()
            refused = live(second)
            assert refused.closed and refused.process is None
            assert "already runs 1 agent session, its limit" in refused.error
            assert "--max-sessions" in refused.error
            with pytest.raises(ValueError, match="its limit"):
                await second.new_conversation()
            # Stopping one makes room.
            await live(first).close()
            await second.new_conversation()
            assert live(second).session_id
        finally:
            await sessions.shutdown()

    run(check)


def test_the_cap_counts_the_browser_session(config: ChatConfig) -> None:
    async def check() -> None:
        sessions = manager(config.model_copy(update={"max_sessions": 1}))
        sessions.open()
        try:
            await sessions.conversation.start()
            assert sessions.conversation.session_id
            other = host(sessions).session("a")
            await other.start_conversation()
            assert "its limit" in live(other).error
        finally:
            await sessions.shutdown()

    run(check)


def test_max_sessions_must_be_positive(config: ChatConfig) -> None:
    with pytest.raises(ValueError, match="greater than or equal to 1"):
        ChatConfig.model_validate({**config.model_dump(), "max_sessions": 0})


def test_status_files_are_per_session(config: ChatConfig) -> None:
    sessions = manager(config)
    browser = Path(config.status_file)
    browser.write_text("[]")
    other = Path(sessions.status_file("slack:T1/C1"))
    other.write_text("[]")
    sessions.reset_status("slack:T1/C1")
    assert browser.exists() and not other.exists()
    assert sessions.status_file("a") != sessions.status_file("b")


def test_bridge_new_on_another_session_ignores_the_browser_tab(
    config: ChatConfig,
) -> None:
    async def check() -> None:
        sessions = manager(config)
        sessions.open()
        try:
            sessions.attached_tab = cast(WebSocket, object())
            other = host(sessions).session("a")
            first = live(other)
            await other.new_conversation()
            assert first.closed and live(other).session_id
            # The browser's own New is still refused to the bridge.
            with pytest.raises(ValueError, match="open in a browser tab"):
                await host(sessions).new_conversation()
        finally:
            sessions.attached_tab = None
            await sessions.shutdown()

    run(check)


def test_bridge_new_waits_for_its_own_session_only(config: ChatConfig) -> None:
    async def check() -> None:
        sessions = manager(config)
        bridge = host(sessions)
        busy = bridge.session("a")
        live(busy).busy = True
        with pytest.raises(ValueError, match="action to finish"):
            await busy.new_conversation()
        sessions.session("b").replacing = True
        with pytest.raises(ValueError, match="workspace or library operation"):
            await bridge.session("b").new_conversation()

    run(check)


def test_workspace_wide_changes_wait_for_other_sessions(config: ChatConfig) -> None:
    async def check() -> None:
        sessions = manager(config.model_copy(update={"manage_libraries": True}))
        sessions.open()
        try:
            sessions.check_alone("switching workspace")
            other = host(sessions).session("a")
            # An unstarted session holds nothing; a running one does.
            sessions.check_alone("switching workspace")
            await other.start_conversation()
            with pytest.raises(ValueError, match=r"Stop the other sessions \(a\)"):
                sessions.check_alone("switching workspace")
            current = sessions.shared["libraries"]
            sessions.check_libraries(current, None)
            with pytest.raises(ValueError, match="before changing libraries"):
                sessions.check_libraries([*current, "email"], None)
            with pytest.raises(ValueError, match="open in session a"):
                sessions.check_unclaimed(live(other).identifier)
            await sessions.close_others()
            assert live(other).closed
            sessions.check_alone("switching workspace")
            sessions.check_libraries(["email"], None)
            sessions.check_unclaimed(live(other).identifier)
        finally:
            await sessions.shutdown()

    run(check)


def test_other_sessions_take_the_authorized_libraries(config: ChatConfig) -> None:
    activations: list[tuple[list[Path], bool]] = []
    sessions = SessionManager(
        FastAPI(),
        config.model_copy(update={"manage_libraries": True}),
        lambda roots, paused: activations.append((roots, paused)),
        list_approval_requests=no_requests,
        decide_approval_request=no_decision,
    )
    browser = sessions.selected_config(None, [], pause=True)
    assert activations == [([], True)]
    other = sessions.session("a").conversation.config
    # Opening another session never changes the approval service's selection.
    assert activations == [([], True)]
    assert other.libraries == browser.libraries
    assert other.library_fingerprint == browser.library_fingerprint
    assert other.bridge == browser.bridge
    assert other.approvals_paused


def recording_manager(
    config: ChatConfig, activations: list[tuple[list[Path], bool]]
) -> SessionManager:
    return SessionManager(
        FastAPI(),
        config.model_copy(update={"manage_libraries": True}),
        lambda roots, paused: activations.append((list(roots), paused)),
        list_approval_requests=no_requests,
        decide_approval_request=no_decision,
    )


def pretend_running(sessions: SessionManager, key: str) -> Conversation:
    """Mark a session's agent as running without starting a process."""
    conversation = sessions.session(key).conversation
    conversation.process = cast(Any, object())
    return conversation


def test_a_saved_chat_with_changed_files_never_deauthorizes_a_running_session(
    config: ChatConfig,
) -> None:
    activations: list[tuple[list[Path], bool]] = []
    sessions = recording_manager(config, activations)
    sessions.selected_config(None, [])
    authorized = dict(sessions.shared)
    running = pretend_running(sessions, "a")
    stale = {
        "state": {"agent": "claude", "libraries": [], "libraryFingerprint": "stale"}
    }
    # The browser's Select is refused up front ...
    with pytest.raises(ValueError, match=r"Other sessions \(a\)"):
        sessions.check_libraries([], "stale")
    sessions.check_libraries([], authorized["library_fingerprint"])
    sessions.check_libraries([], None)
    # ... and were it not, the selection would stay: only the browser's
    # conversation carries the error.
    before = list(activations)
    browser = sessions.selected_config(stale)
    assert browser.startup_error and browser.libraries_changed
    assert activations == before
    assert sessions.shared == authorized
    # So the browser can continue with the current files.
    sessions.check_libraries([], authorized["library_fingerprint"])
    running.process = None


def test_a_pause_reaches_the_service_while_another_session_runs(
    config: ChatConfig,
) -> None:
    activations: list[tuple[list[Path], bool]] = []
    sessions = recording_manager(config, activations)
    sessions.selected_config(None, [])
    authorized = dict(sessions.shared)
    running = pretend_running(sessions, "a")
    other = Path(config.cwd) / "other"
    sessions.authorize([other], True, {**authorized, "libraries": ["other"]})
    # The roots stay; the pause applies, since it only makes approvals stricter.
    assert activations[-1] == ([], True)
    assert sessions.shared == {**authorized, "approvals_paused": True}
    running.process = None


def test_an_unstarted_session_takes_a_later_selection(config: ChatConfig) -> None:
    activations: list[tuple[list[Path], bool]] = []
    sessions = recording_manager(config, activations)
    sessions.selected_config(None, [])
    opened = sessions.session("a").conversation
    status_file = opened.config.status_file
    sessions.authorize(
        [],
        False,
        {"libraries": ["new"], "library_fingerprint": "f", "bridge": ["new-tools"]},
    )
    assert opened.config.bridge == ["new-tools"]
    assert opened.config.libraries == ["new"]
    assert opened.config.status_file == status_file
    # A workspace switch authorizes nothing in the new project until the
    # browser's conversation selects libraries there.
    switched: list[Path] = []

    def activate_workspace(project: Path, reset: bool) -> dict[str, str]:
        switched.append(project)
        return {"token": "new"}

    sessions.activate_workspace = activate_workspace
    assert sessions.activate_project(Path(config.cwd), False) == {"token": "new"}
    assert sessions.shared == {"startup_error": NO_SHARED_LIBRARIES}
    assert sessions.session("b").conversation.config.startup_error


def test_no_session_opens_during_a_workspace_switch(config: ChatConfig) -> None:
    sessions = manager(config)
    sessions.switching = True
    with pytest.raises(ValueError, match="workspace is switching"):
        host(sessions).session("a")
    assert list(sessions.sessions) == [DEFAULT_SESSION]


def test_a_stopped_bridge_stops_the_sessions_only_it_followed(
    config: ChatConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeping = asyncio.Event()
    opens: list[Conversation] = []

    class OpensAndQuits:
        def __init__(self, host: BridgeHost) -> None:
            self.host = host

        async def run(self) -> None:
            await keeping.wait()
            opens.append(live(self.host.session("slack:T1/C1")))
            self.host.session("shared")

    class Keeps:
        def __init__(self, host: BridgeHost) -> None:
            self.host = host

        async def run(self) -> None:
            self.host.session("shared")
            keeping.set()
            await asyncio.Event().wait()

    monkeypatch.setenv(BRIDGES_ENV, "opener,keeper")
    monkeypatch.setattr(
        "clauz3.sessions.chat.bridge_factories",
        lambda names: {"opener": OpensAndQuits, "keeper": Keeps},
    )

    async def check() -> None:
        sessions = manager(config)
        opener, keeper = sessions.start_bridges()
        await opener
        assert "slack:T1/C1" not in sessions.sessions
        (opened,) = opens
        # Nothing can reach it any more, so it stops rather than hold a slot
        # under the cap or block the browser's workspace changes, and leaves
        # the registry.
        assert opened.closed and opened.observers == set()
        # A session another bridge still follows stays.
        shared = sessions.sessions["shared"]
        assert len(shared.events) == 1 and not shared.conversation.closed
        assert len(sessions.bridge_events) == 1
        keeper.cancel()
        await asyncio.gather(keeper, return_exceptions=True)
        assert shared.conversation.closed and "shared" not in sessions.sessions
        assert sessions.bridge_events == []
        assert sessions.conversation.observers == set()
        assert not sessions.conversation.closed

    run(check)


def test_no_session_starts_during_a_library_operation(config: ChatConfig) -> None:
    async def check() -> None:
        sessions = manager(config.model_copy(update={"manage_libraries": True}))
        assert sessions.libraries is not None
        other = host(sessions).session("a")
        sessions.libraries.busy = True
        await other.start_conversation()
        assert "library operation is in progress" in live(other).error
        assert live(other).process is None
        # The browser's own conversation is guarded by the browser's checks.
        assert sessions.admission(sessions.conversation) == ""

    run(check)


def test_a_declined_selection_stops_the_browsers_conversation(
    config: ChatConfig,
) -> None:
    activations: list[tuple[list[Path], bool]] = []
    sessions = recording_manager(config, activations)
    sessions.selected_config(None, [])
    running = pretend_running(sessions, "a")
    # Another session runs with another selection (say it changed while the
    # browser awaited its adapter check).
    sessions.shared = {**sessions.shared, "libraries": ["other"]}
    before = list(activations)
    browser = sessions.selected_config(None, [])
    assert browser.startup_error == SESSIONS_HOLD_LIBRARIES
    assert activations == before and sessions.shared["libraries"] == ["other"]
    running.process = None


def test_no_session_starts_while_the_browser_replaces_its_conversation(
    config: ChatConfig,
) -> None:
    sessions = manager(config)
    other = sessions.session("a").conversation
    sessions.replacing = True
    assert "switching workspace or conversation" in sessions.admission(other)
    assert sessions.admission(sessions.conversation) == ""


def test_the_pause_stays_while_another_session_runs(config: ChatConfig) -> None:
    activations: list[tuple[list[Path], bool]] = []
    sessions = recording_manager(config, activations)
    sessions.selected_config(None, [], pause=True)
    running = pretend_running(sessions, "a")
    # Same libraries, unpaused: the selection is the same, the pause stays.
    sessions.selected_config(None, [])
    assert activations[-1] == ([], True)
    assert sessions.shared["approvals_paused"]
    running.process = None
    sessions.selected_config(None, [])
    assert activations[-1] == ([], False)


class Opener:
    """A bridge that keeps its host for the test to drive."""

    hosts: list[BridgeHost] = []

    def __init__(self, host: BridgeHost) -> None:
        Opener.hosts.append(host)

    async def run(self) -> None:
        await asyncio.Event().wait()


def test_a_bridge_session_beside_the_browser_through_the_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from clauz3.approvals.service import create_approval_app

    email = ROOT / "examples/email"
    Opener.hosts.clear()
    monkeypatch.setenv(BRIDGES_ENV, "opener")
    monkeypatch.setattr(
        "clauz3.sessions.chat.bridge_factories", lambda names: {"opener": Opener}
    )
    chat_config = ChatConfig(
        command=[sys.executable, str(AGENT)],
        cwd=str(email),
        bridge=[
            sys.executable,
            "-P",
            "-m",
            "clauz3.sessions.tools",
            str(email),
            str(email / "cz3tools/email/trusted"),
        ],
        runner_env={},
        status_file=str(tmp_path / "runs.json"),
        libraries=["email"],
    )
    app = create_approval_app(
        auth_token="submit", decision_token="decide", chat_config=chat_config
    )
    with TestClient(
        app, base_url="http://127.0.0.1", client=("127.0.0.1", 1)
    ) as client:
        portal = client.portal
        assert portal is not None and len(Opener.hosts) == 1
        (browser_host,) = Opener.hosts
        slack = browser_host.session("slack:T1/C1")
        portal.call(slack.start_conversation)
        conversation = live(slack)
        assert conversation.session_id

        async def prompt() -> None:
            conversation.submit("hello")

        portal.call(prompt)
        for _ in range(500):
            if any(e["method"] == "clauz3/turn_end" for e in _drain(slack)):
                break
            time.sleep(0.01)
        else:
            raise AssertionError("the bridge session's turn never ended")
        browser = cast(Conversation, cast(FastAPI, client.app).state.conversation)
        assert browser is not conversation and browser.turn == 0

        assert client.get("/ui/login?key=decide").status_code == 200
        with client.websocket_connect(
            "ws://127.0.0.1/api/chat/acp", headers={"Origin": "http://127.0.0.1"}
        ) as ws:
            restored = ws.receive_json()
            assert restored["method"] == "clauz3/restore"
            assert restored["params"]["conversationId"] == browser.identifier
            # Both agents run at once.
            while not (message := ws.receive_json())["params"].get("sessionId"):
                pass
            assert browser.process and conversation.process
            # The bridge session's conversation can't be opened twice.
            ws.send_json(
                {
                    "method": "clauz3/select",
                    "params": {"id": conversation.identifier},
                }
            )
            while (message := ws.receive_json())["method"] != "clauz3/notice":
                pass
            assert "open in session slack:T1/C1" in message["params"]["text"]
        assert not conversation.closed


def _drain(host: BridgeHost) -> list[dict[str, Any]]:
    events = []
    while not host.events.empty():
        events.append(host.events.get_nowait())
    return events


def test_the_browser_cannot_select_a_stale_chat_while_a_bridge_session_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: ChatConfig
) -> None:
    """Through the server: a saved chat whose library files changed would
    de-authorize the running session's libraries, so Select is refused."""
    from fastapi.testclient import TestClient

    from clauz3.approvals.service import create_approval_app

    Opener.hosts.clear()
    monkeypatch.setenv(BRIDGES_ENV, "opener")
    monkeypatch.setattr(
        "clauz3.sessions.chat.bridge_factories", lambda names: {"opener": Opener}
    )
    app = create_approval_app(
        auth_token="submit",
        decision_token="decide",
        chat_config=config.model_copy(update={"manage_libraries": True}),
    )
    with TestClient(
        app, base_url="http://127.0.0.1", client=("127.0.0.1", 1)
    ) as client:
        portal = client.portal
        assert portal is not None
        (browser_host,) = Opener.hosts
        slack = browser_host.session("slack:T1/C1")
        portal.call(slack.start_conversation)
        assert live(slack).session_id
        store = live(browser_host).store
        assert store is not None
        stale = store.create()
        store.save(
            stale,
            {"agent": "claude", "libraries": [], "libraryFingerprint": "stale"},
        )

        assert client.get("/ui/login?key=decide").status_code == 200
        with client.websocket_connect(
            "ws://127.0.0.1/api/chat/acp", headers={"Origin": "http://127.0.0.1"}
        ) as ws:
            while not ws.receive_json()["params"].get("sessionId"):
                pass
            ws.send_json({"method": "clauz3/select", "params": {"id": stale}})
            while (message := ws.receive_json())["method"] != "clauz3/notice":
                pass
            assert "stop them before changing libraries" in message["params"]["text"]
            assert live(browser_host).identifier != stale
            # Nor switch workspace ...
            ws.send_json(
                {
                    "method": "clauz3/workspace",
                    "params": {"tutorial": "email", "stop": True},
                }
            )
            while (message := ws.receive_json())["method"] != "clauz3/notice":
                pass
            assert "Stop the other sessions (slack:T1/C1)" in message["params"]["text"]
            assert live(browser_host).config.cwd == config.cwd
        # ... nor apply library changes.
        applied = client.post(
            "/api/workspace/libraries/apply",
            json={"id": "anything"},
            headers={"Origin": "http://127.0.0.1"},
        )
        assert applied.status_code == 400
        assert "Stop the other sessions (slack:T1/C1)" in applied.json()["detail"]
        assert not live(slack).closed
