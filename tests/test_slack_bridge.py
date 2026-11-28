"""Tests for the Slack Socket Mode ingress and Block Kit approval bridge."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from clauz3.approvals.decisions import Decision
from clauz3.credentials import set_credential
from clauz3.sessions.slack_bridge import (
    ACTION_APPROVE_ONCE,
    ACTION_APPROVE_REMEMBER,
    ACTION_REJECT,
    SlackSocketBridge,
    build_approval_blocks,
    parse_text_approval_decision,
    resolve_slack_bridge_config,
    strip_bot_mention,
)


class _DummyConversation:
    def __init__(self) -> None:
        self.submitted: list[str] = []
        self.closed_count = 0

    def submit(self, text: str) -> None:
        self.submitted.append(text)

    async def close(self) -> None:
        self.closed_count += 1

    def state(self) -> dict[str, Any]:
        return {
            "cwd": "/Users/cjm/repos/stuff",
            "busy": False,
            "turn": len(self.submitted),
            "libraries": ["filesystem", "slack"],
        }


def test_strip_bot_mention() -> None:
    assert strip_bot_mention("<@U123BOT> say hello", "U123BOT") == "say hello"
    assert strip_bot_mention("<@U123BOT>: list channels", "U123BOT") == "list channels"
    assert strip_bot_mention("plain message", "U123BOT") == "plain message"


def test_build_approval_blocks_pending_and_decided() -> None:
    record = {
        "request_id": "req-123",
        "target": "main",
        "guarantees": ["slack.only_channels(['#new-channel'])"],
        "contract_descriptions": {
            "slack.only_channels(['#new-channel'])": (
                "Slack channel reads, messages, and thread replies access only "
                "['#new-channel']."
            )
        },
        "program": "def main():\n    pass\n",
        "profile_eligible": True,
    }
    pending_blocks = build_approval_blocks(record)
    actions_block = next(b for b in pending_blocks if b["type"] == "actions")
    action_ids = [el["action_id"] for el in actions_block["elements"]]
    assert action_ids == [
        ACTION_APPROVE_ONCE,
        ACTION_APPROVE_REMEMBER,
        ACTION_REJECT,
    ]

    decided_blocks = build_approval_blocks(
        record, decided_label="✅ *Approved once* by <@UOP>"
    )
    assert all(b["type"] != "actions" for b in decided_blocks)
    assert decided_blocks[-1]["type"] == "context"


def test_resolve_slack_bridge_config_uses_credentials_and_auth_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUZ3_HOME", str(tmp_path / "clauz3_home"))
    for key in (
        "SLACK_APP_TOKEN",
        "SLACK_BOT_TOKEN",
        "SLACK_USER_TOKEN",
        "SLACK_OPERATOR_USER_ID",
    ):
        monkeypatch.delenv(key, raising=False)

    assert resolve_slack_bridge_config() is None

    set_credential("SLACK_APP_TOKEN", "xapp-1-test")
    set_credential("SLACK_BOT_TOKEN", "xoxb-test")
    set_credential("SLACK_USER_TOKEN", "xoxp-user")

    def fake_post(
        method: str,
        token: str,
        payload: dict[str, Any] | None = None,
        *,
        api_base: str = "",
    ) -> dict[str, Any]:
        assert method == "auth.test"
        assert token == "xoxp-user"
        return {"ok": True, "user_id": "U_OPERATOR_1"}

    monkeypatch.setattr("clauz3.sessions.slack_bridge.slack_api_post", fake_post)
    cfg = resolve_slack_bridge_config()
    assert cfg == ("xapp-1-test", "xoxb-test", "U_OPERATOR_1")


def test_bridge_routes_operator_mention_and_streams_reply() -> None:
    async def run() -> None:
        conv = _DummyConversation()
        api_calls: list[tuple[str, dict[str, Any]]] = []
        started = 0

        async def start_conv() -> None:
            nonlocal started
            started += 1

        async def new_conv() -> None:
            pass

        bridge = SlackSocketBridge(
            app_token="xapp-1-test",
            bot_token="xoxb-test",
            operator_user_id="U_OP",
            get_conversation=lambda: conv,
            start_conversation=start_conv,
            new_conversation=new_conv,
            list_requests=lambda: [],
            decide_request=lambda _req, _dec: {},
        )
        bridge.bot_user_id = "U_BOT"

        async def fake_api(
            method: str,
            payload: dict[str, Any] | None = None,
            *,
            token: str | None = None,
        ) -> dict[str, Any]:
            api_calls.append((method, payload or {}))
            return {"ok": True, "ts": "1731620099.000200", "channel": "C_CHAN"}

        bridge._api = fake_api  # type: ignore[method-assign]

        # 1. Non-operator mention is ignored (fail-closed)
        await bridge.handle_socket_envelope(
            {
                "type": "events_api",
                "payload": {
                    "event": {
                        "type": "app_mention",
                        "user": "U_INTRUDER",
                        "channel": "C_CHAN",
                        "ts": "1731620000.000100",
                        "text": "<@U_BOT> do something bad",
                    }
                },
            }
        )
        assert conv.submitted == []

        # 2. Operator mention submits prompt and records thread target
        await bridge.handle_socket_envelope(
            {
                "type": "events_api",
                "payload": {
                    "event": {
                        "type": "app_mention",
                        "user": "U_OP",
                        "channel": "C_CHAN",
                        "ts": "1731620001.000100",
                        "text": "<@U_BOT> say hello in #new-channel",
                    }
                },
            }
        )
        assert started == 1
        assert conv.submitted == ["say hello in #new-channel"]

        # 3. Conversation chunks and turn_end post back to the thread
        await bridge.handle_conversation_event(
            {
                "method": "session/update",
                "params": {
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": "Hello from "},
                    }
                },
            }
        )
        await bridge.handle_conversation_event(
            {
                "method": "session/update",
                "params": {
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": "Clauz3!"},
                    }
                },
            }
        )
        await bridge.handle_conversation_event(
            {"method": "clauz3/turn_end", "params": {}}
        )

        assert api_calls == [
            (
                "chat.postMessage",
                {
                    "channel": "C_CHAN",
                    "thread_ts": "1731620001.000100",
                    "text": "Hello from Clauz3!",
                },
            )
        ]

    asyncio.run(run())


def test_status_reply_never_posts_the_web_ui_sign_in_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The sign-in URL carries the approver key, so it must stay out of Slack."""
    monkeypatch.setattr(
        "clauz3.approvals.login_links.login_url",
        lambda port=None: "http://127.0.0.1:8765/ui/login?key=approver-secret",
    )

    async def run() -> None:
        conv = _DummyConversation()
        posted: list[dict[str, Any]] = []

        async def noop() -> None:
            pass

        bridge = SlackSocketBridge(
            app_token=None,
            bot_token="xoxb-test",
            operator_user_id="U_OP",
            get_conversation=lambda: conv,
            start_conversation=noop,
            new_conversation=noop,
            list_requests=lambda: [],
            decide_request=lambda _req, _dec: {},
        )
        bridge.bot_user_id = "U_BOT"

        async def fake_api(
            method: str,
            payload: dict[str, Any] | None = None,
            *,
            token: str | None = None,
        ) -> dict[str, Any]:
            posted.append(payload or {})
            return {"ok": True, "ts": "1731620099.000200", "channel": "C_CHAN"}

        bridge._api = fake_api  # type: ignore[method-assign]
        await bridge.handle_socket_envelope(
            {
                "type": "events_api",
                "payload": {
                    "event": {
                        "type": "app_mention",
                        "user": "U_OP",
                        "channel": "C_CHAN",
                        "ts": "1731620001.000100",
                        "text": "<@U_BOT> status",
                    }
                },
            }
        )
        assert len(posted) == 1
        assert "*Workspace:*" in posted[0]["text"]
        assert "approver-secret" not in str(posted)
        assert "xoxb-test" not in str(posted)

    asyncio.run(run())


def test_bridge_posts_approval_card_and_handles_operator_button_decision() -> None:
    async def run() -> None:
        conv = _DummyConversation()
        api_calls: list[tuple[str, dict[str, Any]]] = []
        decisions: list[tuple[str, Decision]] = []
        pending_records: list[dict[str, Any]] = [
            {
                "request_id": "req-abc",
                "status": "pending",
                "target": "main",
                "guarantees": ["slack.only_channels(['#new-channel'])"],
                "contract_descriptions": {
                    "slack.only_channels(['#new-channel'])": "Only #new-channel"
                },
                "program": "def main():\n    pass\n",
                "profile_eligible": True,
            }
        ]

        def decide(req_id: str, decision: Decision) -> dict[str, Any]:
            decisions.append((req_id, decision))
            pending_records[0]["status"] = "approved"
            return {"decision": decision.value}

        bridge = SlackSocketBridge(
            app_token="xapp-1-test",
            bot_token="xoxb-test",
            operator_user_id="U_OP",
            get_conversation=lambda: conv,
            start_conversation=lambda: asyncio.sleep(0),
            new_conversation=lambda: asyncio.sleep(0),
            list_requests=lambda: pending_records,
            decide_request=decide,
        )

        async def fake_api(
            method: str,
            payload: dict[str, Any] | None = None,
            *,
            token: str | None = None,
        ) -> dict[str, Any]:
            api_calls.append((method, payload or {}))
            if method == "conversations.open":
                return {"ok": True, "channel": {"id": "D_OP_DM"}}
            return {"ok": True, "ts": "1731620555.000100", "channel": "D_OP_DM"}

        bridge._api = fake_api  # type: ignore[method-assign]

        # Syncing pending approvals opens operator DM and posts the card
        await bridge.sync_approval_cards()
        assert [c[0] for c in api_calls] == ["conversations.open", "chat.postMessage"]
        assert "req-abc" in bridge.posted_Interactive_cards

        # Non-operator click is ignored
        await bridge.handle_socket_envelope(
            {
                "type": "interactive",
                "payload": {
                    "type": "block_actions",
                    "user": {"id": "U_OTHER"},
                    "actions": [{"action_id": ACTION_APPROVE_ONCE, "value": "req-abc"}],
                },
            }
        )
        assert decisions == []

        # Operator click approves and updates the Slack card
        await bridge.handle_socket_envelope(
            {
                "type": "interactive",
                "payload": {
                    "type": "block_actions",
                    "user": {"id": "U_OP"},
                    "actions": [{"action_id": ACTION_APPROVE_ONCE, "value": "req-abc"}],
                },
            }
        )
        assert decisions == [("req-abc", Decision.APPROVED_ONCE)]
        assert api_calls[-1][0] == "chat.update"
        assert api_calls[-1][1]["ts"] == "1731620555.000100"

    asyncio.run(run())


def test_parse_text_approval_decision() -> None:
    assert parse_text_approval_decision("approve") == (
        Decision.APPROVED_ONCE,
        "✅ *Approved once*",
    )
    assert parse_text_approval_decision("Approve!") == (
        Decision.APPROVED_ONCE,
        "✅ *Approved once*",
    )
    assert parse_text_approval_decision("always") == (
        Decision.APPROVED_REMEMBER,
        "✅ *Always allowed*",
    )
    assert parse_text_approval_decision("reject") == (
        Decision.REJECTED,
        "❌ *Rejected*",
    )
    assert parse_text_approval_decision("what files are in this repo?") is None


def test_poll_channels_once_discovers_mention_and_text_approval() -> None:
    async def run() -> None:
        conv = _DummyConversation()
        decisions: list[tuple[str, Decision]] = []
        pending_records: list[dict[str, Any]] = []
        thread_replies: list[dict[str, Any]] = []

        def decide(req_id: str, decision: Decision) -> dict[str, Any]:
            decisions.append((req_id, decision))
            for r in pending_records:
                if r["request_id"] == req_id:
                    r["status"] = "approved"
            return {"decision": decision.value}

        bridge = SlackSocketBridge(
            app_token=None,
            bot_token="xoxb-test",
            operator_user_id="U_OP",
            get_conversation=lambda: conv,
            start_conversation=lambda: asyncio.sleep(0),
            new_conversation=lambda: asyncio.sleep(0),
            list_requests=lambda: pending_records,
            decide_request=decide,
        )
        bridge.bot_user_id = "U_BOT"

        import time

        recent_ts = f"{time.time() - 5.0:.6f}"
        older_ts = f"{time.time() - 10.0:.6f}"
        thread_replies.append(
            {
                "user": "U_OP",
                "ts": recent_ts,
                "thread_ts": recent_ts,
                "text": "<@U_BOT> what files are in this repo?",
            }
        )

        async def fake_api_get(
            method: str,
            params: dict[str, Any] | None = None,
            *,
            token: str | None = None,
        ) -> dict[str, Any]:
            if method == "conversations.list":
                return {
                    "ok": True,
                    "channels": [{"id": "C_NEW", "is_member": True}],
                }
            if method == "conversations.history":
                return {
                    "ok": True,
                    "messages": [
                        {
                            "user": "U_OP",
                            "ts": recent_ts,
                            "text": "<@U_BOT> what files are in this repo?",
                        },
                        {
                            "user": "U_OP",
                            "ts": older_ts,
                            "text": "<@U_BOT> status",
                        },
                    ],
                }
            if method == "conversations.replies":
                return {
                    "ok": True,
                    "messages": list(thread_replies),
                }
            return {"ok": True}

        async def fake_api(
            method: str,
            payload: dict[str, Any] | None = None,
            *,
            token: str | None = None,
        ) -> dict[str, Any]:
            return {"ok": True, "ts": "1731620999.000100", "channel": "C_NEW"}

        bridge._api_get = fake_api_get  # type: ignore[method-assign]
        bridge._api = fake_api  # type: ignore[method-assign]

        # First poll processes the latest unanswered mention and marks older as seen
        await bridge.poll_channels_once()
        assert conv.submitted == ["what files are in this repo?"]
        assert ("C_NEW", recent_ts) in bridge.seen_events
        assert ("C_NEW", older_ts) in bridge.seen_events

        # Add a pending approval card and an "approve" reply -> next poll resolves it
        pending_records.append(
            {
                "request_id": "req-thread-1",
                "status": "pending",
                "target": "main",
                "guarantees": [],
                "contract_descriptions": {},
                "program": "def main():\n    pass\n",
                "profile_eligible": True,
            }
        )
        await bridge.sync_approval_cards()
        thread_replies.append(
            {
                "user": "U_OP",
                "ts": f"{time.time() - 1.0:.6f}",
                "thread_ts": recent_ts,
                "text": "approve",
            }
        )
        await bridge.poll_channels_once()
        assert decisions == [("req-thread-1", Decision.APPROVED_ONCE)]
        assert conv.submitted == ["what files are in this repo?"]

    asyncio.run(run())
