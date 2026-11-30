"""Tests for the chat-bridge extension point, using a fake bridge."""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from clauz3.approvals.decisions import Decision
from clauz3.approvals.service import create_approval_app
from clauz3.sessions.bridges import (
    BRIDGES_ENV,
    BridgeHost,
    DecisionRefused,
    bridge_factories,
)
from clauz3.sessions.chat import ChatConfig, Conversation

ROOT = Path(__file__).resolve().parents[1]
EMAIL = ROOT / "examples/email"
AUTH = {"Authorization": "Bearer submit"}


def _chat_config(tmp_path: Path) -> ChatConfig:
    return ChatConfig(
        command=[sys.executable, str(ROOT / "tests/fixtures/workspace_agent.py")],
        cwd=str(EMAIL),
        bridge=[
            sys.executable,
            "-P",
            "-m",
            "clauz3.sessions.tools",
            str(EMAIL),
            str(EMAIL / "cz3tools/email/trusted"),
        ],
        runner_env={},
        status_file=str(tmp_path / "runs.json"),
        libraries=["email"],
    )


class FakeBridge:
    """Records its host and every conversation event until cancelled."""

    instances: list[FakeBridge] = []

    def __init__(self, host: BridgeHost) -> None:
        self.host = host
        self.events: list[dict[str, Any]] = []
        self.running = threading.Event()
        self.cancelled = False
        FakeBridge.instances.append(self)

    async def run(self) -> None:
        self.running.set()
        try:
            while True:
                self.events.append(await self.host.events.get())
        except asyncio.CancelledError:
            self.cancelled = True
            raise


class CrashingBridge:
    def __init__(self, host: BridgeHost) -> None:
        pass

    async def run(self) -> None:
        raise RuntimeError("bridge bug")


@pytest.fixture
def factories(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[list[str]]]:
    """Install the fake bridges in place of entry points; record lookups."""
    FakeBridge.instances.clear()
    lookups: list[list[str]] = []
    installed = {"fake": FakeBridge, "crashing": CrashingBridge}

    def fake_factories(names: list[str]) -> dict[str, Any]:
        lookups.append(names)
        return {name: installed[name] for name in names if name in installed}

    monkeypatch.setattr("clauz3.sessions.chat.bridge_factories", fake_factories)
    yield lookups


def _wait_for(predicate: Any) -> None:
    for _ in range(500):
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition never became true")


def _client(tmp_path: Path) -> TestClient:
    app = create_approval_app(
        auth_token="submit", decision_token="decide", chat_config=_chat_config(tmp_path)
    )
    return TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1))


def _conversation(client: TestClient) -> Conversation:
    return cast(Conversation, cast(FastAPI, client.app).state.conversation)


def _submit(client: TestClient, body: dict[str, Any]) -> None:
    threading.Thread(
        target=lambda: client.post("/requests", json=body, headers=AUTH), daemon=True
    ).start()
    _wait_for(
        lambda: (
            client.get(f"/requests/{body['request_id']}", headers=AUTH).status_code
            == 200
        )
    )


@pytest.mark.parametrize("names", ["", "other"])
def test_no_bridge_runs_unless_named(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    factories: list[list[str]],
    names: str,
) -> None:
    if names:
        monkeypatch.setenv(BRIDGES_ENV, names)
    with _client(tmp_path):
        pass
    assert FakeBridge.instances == []
    assert factories == ([["other"]] if names else [])


def test_bridge_gets_the_services_hooks_and_the_event_stream(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    factories: list[list[str]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv(BRIDGES_ENV, "crashing, fake")
    with _client(tmp_path) as client:
        _wait_for(
            lambda: FakeBridge.instances and FakeBridge.instances[0].running.is_set()
        )
        (bridge,) = FakeBridge.instances
        host = bridge.host
        conversation = _conversation(client)
        assert host.conversation() is conversation
        assert host.list_requests() == []

        # The bridge sees what the conversation publishes; the crashing
        # bridge did not take the server down.
        async def publish_state() -> None:
            conversation.changed()

        assert client.portal is not None
        client.portal.call(publish_state)
        _wait_for(lambda: any(e["method"] == "clauz3/state" for e in bridge.events))
        # The crashed bridge's queue is no longer fed.
        assert conversation.observers == {host.events}

        with pytest.raises(DecisionRefused) as missing:
            host.decide_request(
                "nope", Decision.APPROVED_ONCE, shown={"program_sha256": "x"}
            )
        assert missing.value.status == 404
    assert bridge.cancelled
    assert factories == [["crashing", "fake"]]
    assert "Chat bridge 'crashing' stopped" in caplog.text


def test_decisions_are_bound_to_what_the_bridge_showed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, factories: list[list[str]]
) -> None:
    """Checked under the lock that signs the receipt, in policy mode too."""
    monkeypatch.setenv(BRIDGES_ENV, "fake")
    with _client(tmp_path) as client:
        _wait_for(
            lambda: FakeBridge.instances and FakeBridge.instances[0].running.is_set()
        )
        host = FakeBridge.instances[0].host
        _submit(client, {"request_id": "clr_b", "program_sha256": "aaa"})
        assert [r["request_id"] for r in host.list_requests()] == ["clr_b"]

        with pytest.raises(DecisionRefused, match="changed after it was shown") as old:
            host.decide_request(
                "clr_b", Decision.APPROVED_ONCE, shown={"program_sha256": "bbb"}
            )
        assert old.value.status == 409
        for decision, shown, reason in (
            (Decision.AUTO_APPROVED, {"program_sha256": "aaa"}, "a person's decision"),
            (Decision.APPROVED_ONCE, {}, "must include program_sha256"),
        ):
            with pytest.raises(DecisionRefused, match=reason) as refused:
                host.decide_request("clr_b", decision, shown=shown)
            assert refused.value.status == 400
        host.decide_request("clr_b", Decision.REJECTED, shown={"program_sha256": "aaa"})
        with pytest.raises(DecisionRefused, match="already been decided"):
            host.decide_request(
                "clr_b", Decision.APPROVED_ONCE, shown={"program_sha256": "aaa"}
            )
        assert client.get("/requests/clr_b", headers=AUTH).json()["status"] == "denied"


def test_bridge_new_uses_the_browser_guards_and_keeps_the_event_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, factories: list[list[str]]
) -> None:
    monkeypatch.setenv(BRIDGES_ENV, "fake")
    with _client(tmp_path) as client:
        _wait_for(
            lambda: FakeBridge.instances and FakeBridge.instances[0].running.is_set()
        )
        bridge = FakeBridge.instances[0]
        portal = client.portal
        assert portal is not None
        first = _conversation(client)
        assert first.observers == {bridge.host.events}

        assert client.get("/ui/login?key=decide").status_code == 200
        with client.websocket_connect(
            "ws://127.0.0.1/api/chat/acp", headers={"Origin": "http://127.0.0.1"}
        ):
            with pytest.raises(ValueError, match="open in a browser tab"):
                portal.call(bridge.host.new_conversation)
            assert _conversation(client) is first

        # The tab started the agent; New waits for that startup to finish.
        _wait_for(lambda: not first.lock.locked())
        portal.call(bridge.host.new_conversation)
        second = _conversation(client)
        assert second is not first
        assert bridge.host.conversation() is second
        assert second.observers == {bridge.host.events}


def test_unknown_or_broken_bridges_are_logged(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Broken:
        name = "broken"

        def load(self) -> Any:
            raise ImportError("missing dependency")

    monkeypatch.setattr(
        "clauz3.sessions.bridges.entry_points", lambda group: [Broken()]
    )
    assert bridge_factories(["not-installed", "broken"]) == {}
    assert "not-installed" in caplog.text
    assert "Chat bridge 'broken' could not be loaded" in caplog.text


def test_a_tab_cannot_attach_while_a_bridge_replaces_the_conversation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, factories: list[list[str]]
) -> None:
    monkeypatch.setenv(BRIDGES_ENV, "fake")
    with _client(tmp_path) as client:
        _wait_for(
            lambda: FakeBridge.instances and FakeBridge.instances[0].running.is_set()
        )
        bridge = FakeBridge.instances[0]
        first = _conversation(client)
        closing = threading.Event()
        release = threading.Event()
        real_close = first.close

        async def slow_close() -> None:
            closing.set()
            while not release.is_set():
                await asyncio.sleep(0.01)
            await real_close()

        monkeypatch.setattr(first, "close", slow_close)
        portal = client.portal
        assert portal is not None
        replacing = portal.start_task_soon(bridge.host.new_conversation)
        assert closing.wait(5)

        assert client.get("/ui/login?key=decide").status_code == 200
        with (
            client.websocket_connect(
                "ws://127.0.0.1/api/chat/acp", headers={"Origin": "http://127.0.0.1"}
            ) as ws,
            pytest.raises(WebSocketDisconnect) as refused,
        ):
            ws.receive_json()
        assert refused.value.code == 1013
        release.set()
        replacing.result(timeout=10)
        assert _conversation(client) is not first


def test_the_terminal_bridge_loads_from_its_entry_point_and_chats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_terminal: Any
) -> None:
    """The bundled reference bridge, end to end through the real server."""
    monkeypatch.setattr("sys.stdin", fake_terminal)
    monkeypatch.setenv(BRIDGES_ENV, "terminal")
    with _client(tmp_path) as client:
        _wait_for(lambda: "Terminal bridge attached" in fake_terminal.screen())
        fake_terminal.type("hello\n")
        _wait_for(lambda: "from the fixture." in fake_terminal.screen())
        _submit(client, {"request_id": "clr_t", "program_sha256": "aaa"})
        _wait_for(lambda: "Decide with /approve clr_t" in fake_terminal.screen())
        fake_terminal.type("/reject clr_t\n")
        _wait_for(lambda: "Rejected clr_t." in fake_terminal.screen())
        assert client.get("/requests/clr_t", headers=AUTH).json()["status"] == "denied"
        fake_terminal.type("/quit\n")
        _wait_for(lambda: "the server keeps running" in fake_terminal.screen())
        # The bridge prints its farewell before its observer is released.
        _wait_for(lambda: _conversation(client).observers == set())
    assert "Hello from the fixture. <script>bad()</script>\n" in fake_terminal.screen()
