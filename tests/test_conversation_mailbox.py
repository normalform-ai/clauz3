"""The conversation mailbox: prompts sent while the agent is busy queue up."""

from __future__ import annotations

import asyncio
import doctest
import json
import sys
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession

from clauz3.approvals.service import create_approval_app
from clauz3.sessions import bridges, chat
from clauz3.sessions.chat import ChatConfig, Conversation
from clauz3.sessions.history import ConversationStore

ROOT = Path(__file__).resolve().parents[1]
EMAIL = ROOT / "examples/email"


@pytest.fixture
def config(tmp_path: Path) -> ChatConfig:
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


@pytest.fixture
def store(tmp_path: Path) -> ConversationStore:
    return ConversationStore(tmp_path / "conversations.sqlite", str(tmp_path))


class Agent:
    """Stands in for the ACP agent: each prompt waits until the test ends it."""

    def __init__(self, conversation: Conversation) -> None:
        self.prompts: list[str] = []
        self.turns: list[asyncio.Future[dict[str, Any]]] = []
        conversation.session_id = "fixture"
        cast(Any, conversation).call = self.call

    async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert method == "session/prompt"
        self.prompts.append(params["prompt"][0]["text"])
        turn: asyncio.Future[dict[str, Any]] = (
            asyncio.get_running_loop().create_future()
        )
        self.turns.append(turn)
        return await turn

    async def finish(self) -> None:
        """End the running turn and let the conversation react to it."""
        self.turns[-1].set_result({"stopReason": "end_turn"})
        for _ in range(5):
            await asyncio.sleep(0)

    async def fail(self) -> None:
        """End the running turn with an agent error."""
        self.turns[-1].set_exception(ValueError("Model unavailable"))
        for _ in range(5):
            await asyncio.sleep(0)


@pytest.mark.parametrize("module", [chat, bridges])
def test_doctests(module: Any) -> None:
    result = doctest.testmod(module, optionflags=doctest.ELLIPSIS)
    assert result.attempted and not result.failed


def run(check: Callable[[], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(check())


def queued_text(conversation: Conversation) -> list[str]:
    return [item["text"] for item in conversation.state()["queue"]]


def test_messages_sent_while_busy_run_one_turn_each_in_order(
    config: ChatConfig, store: ConversationStore
) -> None:
    async def check() -> None:
        conversation = Conversation(config, store)
        agent = Agent(conversation)
        assert conversation.submit("first")["position"] == 0
        await asyncio.sleep(0)
        second = conversation.submit("second")
        third = conversation.submit("third")
        assert (second["position"], third["position"]) == (1, 2)
        assert conversation.state()["queue"] == [
            {"id": second["id"], "text": "second", "position": 1},
            {"id": third["id"], "text": "third", "position": 2},
        ]
        assert agent.prompts == ["first"]
        await agent.finish()
        assert agent.prompts == ["first", "second"]
        assert queued_text(conversation) == ["third"]
        await agent.finish()
        await agent.finish()
        assert agent.prompts == ["first", "second", "third"]
        assert not conversation.queue and not conversation.busy
        users = [
            m["params"] for m in conversation.history if m["method"] == "clauz3/user"
        ]
        assert [(u["text"], u["turn"]) for u in users] == [
            ("first", 1),
            ("second", 2),
            ("third", 3),
        ]
        assert users[1]["id"] == second["id"]

    run(check)


def test_a_message_queued_during_startup_runs_when_the_agent_is_ready(
    config: ChatConfig, store: ConversationStore
) -> None:
    async def check() -> None:
        conversation = Conversation(config, store)
        assert conversation.submit("hello")["position"] == 1
        await conversation.start()
        for _ in range(100):
            if any(m["method"] == "clauz3/turn_end" for m in conversation.history):
                break
            await asyncio.sleep(0.05)
        users = [m for m in conversation.history if m["method"] == "clauz3/user"]
        assert [u["params"]["text"] for u in users] == ["hello"]
        assert any(m["method"] == "clauz3/turn_end" for m in conversation.history)
        await conversation.close()

    run(check)


def test_a_silent_agent_holds_the_mailbox(
    config: ChatConfig, store: ConversationStore
) -> None:
    async def check() -> None:
        conversation = Conversation(config.model_copy(update={"agent": "codex"}), store)
        agent = Agent(conversation)
        conversation.submit("first")
        await asyncio.sleep(0)
        conversation.submit("second")
        await agent.finish()
        assert agent.prompts == ["first"]
        assert conversation.state()["queueHeld"]
        await conversation.close()

    run(check)


def test_text_that_can_never_run_is_refused_at_submit(
    config: ChatConfig, store: ConversationStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check() -> None:
        conversation = Conversation(config, store)
        Agent(conversation)
        conversation.submit("first")
        with pytest.raises(ValueError, match="slash commands"):
            conversation.submit("/mcp")
        with pytest.raises(ValueError, match="1–20,000"):
            conversation.submit("  ")
        monkeypatch.setattr("clauz3.sessions.chat.MAX_HISTORY", 1)
        with pytest.raises(ValueError, match="transcript storage"):
            conversation.submit("too much")
        assert not conversation.queue
        assert not conversation.history_limited

    run(check)


def test_the_mailbox_is_saved_and_runs_after_resume(
    config: ChatConfig, store: ConversationStore
) -> None:
    async def check() -> None:
        conversation = Conversation(config, store)
        Agent(conversation)
        conversation.submit("first")
        await asyncio.sleep(0)
        conversation.submit("second")
        conversation.submit("third")
        await conversation.close()
        assert queued_text(conversation) == ["second", "third"]

        saved = store.load(conversation.identifier)
        resumed = Conversation(config, store, saved)
        assert queued_text(resumed) == ["second", "third"]
        assert [i["position"] for i in resumed.state()["queue"]] == [1, 2]
        agent = Agent(resumed)
        # A restored mailbox may be stale: it waits for the operator.
        assert resumed.state()["queueHeld"]
        resumed.advance()
        await asyncio.sleep(0)
        assert agent.prompts == []
        resumed.resume_queue()
        await asyncio.sleep(0)
        assert agent.prompts == ["second"]
        assert not resumed.state()["queueHeld"]
        assert resumed.turn == 2
        await agent.finish()
        assert agent.prompts == ["second", "third"]
        await resumed.close()

    run(check)


def test_cancel_edit_and_clear_queued_messages(
    config: ChatConfig, store: ConversationStore
) -> None:
    async def check() -> None:
        conversation = Conversation(config, store)
        agent = Agent(conversation)
        conversation.submit("first")
        await asyncio.sleep(0)
        second = conversation.submit("second")
        third = conversation.submit("third")
        conversation.edit_queued(third["id"], "third, edited")
        with pytest.raises(ValueError, match="slash commands"):
            conversation.edit_queued(third["id"], "/compact")
        conversation.cancel_queued(second["id"])
        with pytest.raises(ValueError, match="no longer queued"):
            conversation.cancel_queued(second["id"])
        assert queued_text(conversation) == ["third, edited"]
        assert store.load(conversation.identifier)["state"]["queue"][0]["text"] == (
            "third, edited"
        )
        await agent.finish()
        assert agent.prompts == ["first", "third, edited"]
        with pytest.raises(ValueError, match="no longer queued"):
            conversation.edit_queued(third["id"], "too late")
        conversation.submit("fourth")
        conversation.submit("fifth")
        assert conversation.clear_queue() == 2
        assert store.load(conversation.identifier)["state"]["queue"] == []
        await agent.finish()
        assert agent.prompts == ["first", "third, edited"]

    run(check)


def test_a_failed_turn_holds_the_mailbox(
    config: ChatConfig, store: ConversationStore
) -> None:
    async def check() -> None:
        conversation = Conversation(config, store)
        agent = Agent(conversation)
        conversation.submit("first")
        await asyncio.sleep(0)
        conversation.submit("second")
        conversation.submit("third")
        await agent.fail()
        assert conversation.error == "Model unavailable"
        assert agent.prompts == ["first"]
        assert conversation.state()["queueHeld"]
        assert queued_text(conversation) == ["second", "third"]
        # Sending another message releases the mailbox, oldest first.
        assert conversation.submit("fourth")["position"] == 2
        await asyncio.sleep(0)
        assert agent.prompts == ["first", "second"]
        await conversation.close()

    run(check)


def test_the_transcript_budget_refuses_without_freezing_the_queue(
    config: ChatConfig, store: ConversationStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check() -> None:
        conversation = Conversation(config, store)
        agent = Agent(conversation)
        conversation.submit("first")
        await asyncio.sleep(0)
        queued = conversation.submit("second")
        budget = conversation.history_bytes + 300
        monkeypatch.setattr("clauz3.sessions.chat.MAX_HISTORY", budget)
        with pytest.raises(ValueError, match="would not fit"):
            conversation.submit("x" * 300)
        with pytest.raises(ValueError, match="would not fit"):
            conversation.edit_queued(queued["id"], "x" * 300)
        assert not conversation.history_limited
        assert queued_text(conversation) == ["second"]
        await agent.finish()
        assert agent.prompts == ["first", "second"]
        await conversation.close()

    run(check)


def test_output_that_fills_the_transcript_keeps_the_next_message_queued(
    config: ChatConfig, store: ConversationStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check() -> None:
        conversation = Conversation(config, store)
        agent = Agent(conversation)
        conversation.submit("first")
        await asyncio.sleep(0)
        conversation.submit("second")
        # The running turn's output leaves no room for the queued message.
        monkeypatch.setattr(
            "clauz3.sessions.chat.MAX_HISTORY", conversation.history_bytes + 10
        )
        await agent.finish()
        assert agent.prompts == ["first"]
        assert conversation.history_limited
        assert queued_text(conversation) == ["second"]
        with pytest.raises(ValueError, match="storage limit"):
            conversation.submit("third")
        await conversation.close()

    run(check)


def test_the_mailbox_has_a_cap(config: ChatConfig, store: ConversationStore) -> None:
    async def check() -> None:
        conversation = Conversation(config, store)
        Agent(conversation)
        conversation.submit("running")
        await asyncio.sleep(0)
        for index in range(chat.MAX_QUEUE):
            conversation.submit(f"message {index}")
        with pytest.raises(ValueError, match="already queued"):
            conversation.submit("one too many")
        await conversation.close()

    run(check)


def test_stop_ends_the_turn_and_keeps_the_mailbox(
    config: ChatConfig, store: ConversationStore
) -> None:
    async def check() -> None:
        conversation = Conversation(config, store)
        agent = Agent(conversation)
        conversation.submit("first")
        await asyncio.sleep(0)
        conversation.submit("second")
        await conversation.close()
        assert agent.prompts == ["first"]
        assert conversation.closed and not conversation.busy
        assert queued_text(conversation) == ["second"]
        with pytest.raises(ValueError, match="not ready"):
            conversation.submit("third")
        # The UI's "Also clear N queued messages" after Stop.
        assert conversation.clear_queue() == 1
        assert store.load(conversation.identifier)["state"]["queue"] == []

    run(check)


def test_a_queued_message_waits_for_runs_that_outlive_their_turn(
    config: ChatConfig, store: ConversationStore
) -> None:
    status = Path(config.status_file)

    def phase(value: str) -> None:
        status.write_text(json.dumps([{"run_id": "run-1", "phase": value}]))

    async def check() -> None:
        conversation = Conversation(config, store)
        agent = Agent(conversation)
        conversation.submit("first")
        await asyncio.sleep(0)
        phase("awaiting_approval")
        conversation.submit("second")
        await agent.finish()
        assert agent.prompts == ["first"]
        assert queued_text(conversation) == ["second"]
        dispatcher = asyncio.create_task(conversation.dispatch())
        phase("completed")
        for _ in range(40):
            if len(agent.prompts) == 2:
                break
            await asyncio.sleep(0.05)
        dispatcher.cancel()
        assert agent.prompts == ["first", "second"]

    run(check)


def test_library_changes_reach_the_next_turn_that_runs(
    config: ChatConfig, store: ConversationStore
) -> None:
    async def check() -> None:
        conversation = Conversation(config, store)
        agent = Agent(conversation)
        conversation.submit("first")
        await asyncio.sleep(0)
        conversation.submit("second")
        conversation.submit("third")
        conversation.library_changes += ["added gmail"]
        await agent.finish()
        await agent.finish()
        first, second, third = agent.prompts
        assert first == "first"
        assert second.startswith("[clauz3] Your Clauz3 libraries changed: added gmail")
        assert second.endswith("\n\nsecond")
        assert third == "third"

    run(check)


def test_library_changes_while_stopped_reach_the_resumed_queue(
    config: ChatConfig, store: ConversationStore
) -> None:
    async def check() -> None:
        conversation = Conversation(config, store)
        Agent(conversation)
        conversation.submit("first")
        await asyncio.sleep(0)
        conversation.submit("second")
        await conversation.close()
        # The browser's library change replaces the stopped conversation.
        resumed = Conversation(config, store, store.load(conversation.identifier))
        resumed.library_changes += ["removed email"]
        resumed.persist()
        resumed = Conversation(config, store, store.load(conversation.identifier))
        agent = Agent(resumed)
        resumed.resume_queue()
        await asyncio.sleep(0)
        assert agent.prompts[0].startswith(
            "[clauz3] Your Clauz3 libraries changed: removed email"
        )
        assert agent.prompts[0].endswith("\n\nsecond")
        await resumed.close()

    run(check)


def until(ws: WebSocketTestSession, predicate: Any) -> dict[str, Any]:
    for _ in range(200):
        message: dict[str, Any] = ws.receive_json()
        if predicate(message):
            return message
    raise AssertionError("Expected workspace message not received")


def state_where(ws: WebSocketTestSession, predicate: Any) -> dict[str, Any]:
    params: dict[str, Any] = until(
        ws, lambda m: m["method"] == "clauz3/state" and predicate(m["params"])
    )["params"]
    return params


def test_the_browser_queues_edits_stops_and_resumes(config: ChatConfig) -> None:
    app = create_approval_app(
        auth_token="submit", decision_token="decide", chat_config=config
    )
    with TestClient(
        app, base_url="http://127.0.0.1", client=("127.0.0.1", 1)
    ) as client:
        assert client.get("/ui/login?key=decide").status_code == 200
        with client.websocket_connect(
            "ws://127.0.0.1/api/chat/acp", headers={"Origin": "http://127.0.0.1"}
        ) as ws:
            state_where(ws, lambda p: p["sessionId"])
            ws.send_json({"method": "session/prompt", "params": {"prompt": "wait"}})
            assert (
                until(ws, lambda m: m["method"] == "clauz3/queued")["params"][
                    "position"
                ]
                == 0
            )
            ws.send_json({"method": "session/prompt", "params": {"prompt": "hello"}})
            queued = until(ws, lambda m: m["method"] == "clauz3/queued")["params"]
            assert queued["position"] == 1
            ws.send_json({"method": "session/prompt", "params": {"prompt": "drop"}})
            dropped = until(ws, lambda m: m["method"] == "clauz3/queued")["params"]
            ws.send_json(
                {
                    "method": "clauz3/queue_edit",
                    "params": {"id": queued["id"], "text": "hello again"},
                }
            )
            ws.send_json(
                {"method": "clauz3/queue_cancel", "params": {"id": dropped["id"]}}
            )
            state = state_where(ws, lambda p: len(p["queue"]) == 1 and p["busy"])
            assert state["queue"][0]["text"] == "hello again"
            ws.send_json({"method": "session/cancel"})
            stopped = state_where(ws, lambda p: p["ended"])
            assert [q["text"] for q in stopped["queue"]] == ["hello again"]
            # Reopening the stopped conversation from history restores its
            # mailbox, held until the operator sends it.
            identifier = cast(FastAPI, client.app).state.conversation.identifier
            ws.send_json({"method": "clauz3/new"})
            until(ws, lambda m: m["method"] == "clauz3/restore")
            state_where(ws, lambda p: p["sessionId"])
            ws.send_json({"method": "clauz3/select", "params": {"id": identifier}})
            restored = until(ws, lambda m: m["method"] == "clauz3/restore")
            assert [q["text"] for q in restored["params"]["queue"]] == ["hello again"]
            assert restored["params"]["queueHeld"]
            state_where(ws, lambda p: p["sessionId"])
            ws.send_json({"method": "clauz3/queue_resume"})
            user = until(ws, lambda m: m["method"] == "clauz3/user")["params"]
            assert (user["text"], user["turn"]) == ("hello again", 2)
            until(ws, lambda m: m["method"] == "clauz3/turn_end")
            ws.send_json({"method": "session/prompt", "params": {"prompt": "wait"}})
            ws.send_json({"method": "session/prompt", "params": {"prompt": "y"}})
            state_where(ws, lambda p: len(p["queue"]) == 1)
            ws.send_json({"method": "clauz3/queue_clear"})
            assert state_where(ws, lambda p: not p["queue"])["busy"]
