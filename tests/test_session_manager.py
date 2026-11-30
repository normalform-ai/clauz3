"""The session manager: the session server's one live conversation and its state."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable, Coroutine, Mapping
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from starlette.websockets import WebSocket

from clauz3.approvals.decisions import Decision
from clauz3.sessions.bridges import BRIDGES_ENV, BridgeHost
from clauz3.sessions.chat import ChatConfig, Conversation, SessionManager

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
        prompt="Hello",
    )


def no_requests() -> list[dict[str, Any]]:
    return []


def no_decision(
    request_id: str, decision: Decision, /, *, shown: Mapping[str, object]
) -> dict[str, Any]:
    raise AssertionError("no decision expected")


def manager(config: ChatConfig, *, approvals: bool = True) -> SessionManager:
    return SessionManager(
        FastAPI(),
        config,
        list_approval_requests=no_requests if approvals else None,
        decide_approval_request=no_decision if approvals else None,
    )


def test_starts_with_one_unpublished_conversation(config: ChatConfig) -> None:
    sessions = manager(config)
    assert Path(sessions.config.cwd) == Path(config.cwd).resolve()
    assert sessions.launch_project == sessions.config.cwd
    assert sessions.store.project == sessions.config.cwd
    assert not sessions.conversation.closed
    # Nothing names it until the lifespan holds the project lease.
    assert not hasattr(sessions.app.state, "conversation")
    assert sessions.store.list() == []


def test_open_takes_the_lease_and_publishes_the_conversation(
    config: ChatConfig,
) -> None:
    status = Path(config.status_file)
    status.parent.mkdir(parents=True)
    status.write_text("stale")

    async def check() -> None:
        sessions = manager(config)
        sessions.open()
        try:
            assert sessions.app.state.conversation is sessions.conversation
            assert not status.exists()
            # The project lease is exclusive while the manager is open.
            with pytest.raises(ValueError, match="already has a running"):
                manager(config).open()
        finally:
            await sessions.shutdown()
        assert sessions.conversation.closed
        other = manager(config)
        other.open()
        await other.shutdown()

    run(check)


def test_install_makes_a_conversation_live_for_bridges(config: ChatConfig) -> None:
    sessions = manager(config)
    events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    sessions.bridge_events.append(events)
    host = sessions.bridge_host(no_requests, no_decision)
    fresh = Conversation(sessions.config)
    sessions.install(fresh)
    assert sessions.conversation is fresh
    assert sessions.app.state.conversation is fresh
    assert events in fresh.observers
    # A bridge always reaches the live conversation, not the one it began with.
    assert host.conversation() is fresh


@pytest.mark.parametrize(
    ("state", "message"),
    [
        ("attached_tab", "open in a browser tab"),
        ("switching", "workspace or library operation"),
        ("replacing", "workspace or library operation"),
    ],
)
def test_bridge_new_keeps_the_browser_guards(
    config: ChatConfig, state: str, message: str
) -> None:
    async def check() -> None:
        sessions = manager(config)
        before = sessions.conversation
        value = cast(WebSocket, object()) if state == "attached_tab" else True
        setattr(sessions, state, value)
        with pytest.raises(ValueError, match=message):
            await sessions.new_conversation_for_bridge()
        assert sessions.conversation is before
        assert not before.closed

    run(check)


@pytest.mark.parametrize(
    ("busy", "message"),
    [
        ("libraries", "workspace or library operation"),
        ("conversation", "action to finish"),
    ],
)
def test_bridge_new_waits_for_busy_work(
    config: ChatConfig, busy: str, message: str
) -> None:
    async def check() -> None:
        sessions = manager(config.model_copy(update={"manage_libraries": True}))
        assert sessions.libraries is not None
        if busy == "libraries":
            sessions.libraries.busy = True
        else:
            sessions.conversation.busy = True  # A turn is running.
        before = sessions.conversation
        with pytest.raises(ValueError, match=message):
            await sessions.new_conversation_for_bridge()
        assert sessions.conversation is before
        assert not before.closed

    run(check)


def test_bridge_new_waits_for_startup(config: ChatConfig) -> None:
    async def check() -> None:
        sessions = manager(config)
        async with sessions.conversation.lock:
            with pytest.raises(ValueError, match="agent startup"):
                await sessions.new_conversation_for_bridge()

    run(check)


def test_bridge_new_replaces_the_conversation(config: ChatConfig) -> None:
    async def check() -> None:
        sessions = manager(config)
        sessions.open()
        try:
            first = sessions.conversation
            await sessions.new_conversation_for_bridge()
            assert first.closed
            assert sessions.conversation is not first
            assert sessions.app.state.conversation is sessions.conversation
            assert not sessions.replacing
            # A bridge's New never replays the server's startup prompt.
            assert sessions.conversation.config.prompt is None
        finally:
            await sessions.shutdown()

    run(check)


def test_selected_config_without_library_management(config: ChatConfig) -> None:
    sessions = manager(config)
    assert sessions.selected_config(None).prompt == "Hello"
    saved = {"state": {"agent": "claude"}}
    assert sessions.selected_config(saved).prompt is None


def test_start_bridges_needs_the_approval_service(
    config: ChatConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(BRIDGES_ENV, "fake")

    async def check() -> None:
        assert manager(config, approvals=False).start_bridges() == []

    run(check)


def test_a_stopped_bridge_is_no_longer_fed(
    config: ChatConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Quits:
        def __init__(self, host: BridgeHost) -> None:
            self.host = host

        async def run(self) -> None:
            return None

    monkeypatch.setenv(BRIDGES_ENV, "quits")
    monkeypatch.setattr(
        "clauz3.sessions.chat.bridge_factories", lambda names: {"quits": Quits}
    )

    async def check() -> None:
        sessions = manager(config)
        tasks = sessions.start_bridges()
        assert len(tasks) == 1 and len(sessions.bridge_events) == 1
        assert sessions.conversation.observers == set(sessions.bridge_events)
        await asyncio.gather(*tasks)
        assert sessions.bridge_events == []
        assert sessions.conversation.observers == set()

    run(check)
