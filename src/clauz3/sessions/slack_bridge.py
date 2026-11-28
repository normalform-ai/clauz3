"""Slack Socket Mode ingress, channel history poller, and Block Kit approval bridge.

Connects outbound to Slack's Socket Mode WebSocket using ``SLACK_APP_TOKEN``
(``xapp-...``) and ``SLACK_BOT_TOKEN`` (``xoxb-...``) when configured in the
Clauz3 credential store or environment, and also polls joined channels via
``conversations.history`` / ``conversations.replies`` so ``@clauz3`` mentions
and thread replies work even if Slack Event Subscriptions or Interactivity have
not been enabled in the Slack App manifest yet.

Security invariants:
- Fail-closed operator identity: only the Slack user matching
  ``SLACK_OPERATOR_USER_ID`` (or the owner of ``SLACK_USER_TOKEN`` resolved via
  ``auth.test``) can submit prompts or approve/reject proof requests.
- Untrusted workspace members cannot trigger agent turns or record approval
  decisions.
- Approval cards go only to the operator's direct message. A text decision
  counts only as a reply in its card's own thread and decides that card.
- The bridge runs only when ``CLAUZ3_SLACK_BRIDGE=1``.
- Secrets read from the credential store (``SLACK_APP_TOKEN``,
  ``SLACK_BOT_TOKEN``, ``SLACK_USER_TOKEN``) stay in the session service
  process and never enter the agent environment. Tokens exported in the
  operator's shell instead are inherited like any other variable, so prefer
  ``clauz3 credentials set``.
- Nothing posted to Slack carries a token or the web UI sign-in link, which
  holds the approver key.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from http.client import HTTPException as HTTPClientError
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import websockets
from fastapi import HTTPException

from clauz3.approvals.decisions import Decision
from clauz3.credentials import get_credential

DEFAULT_SLACK_API_BASE = "https://slack.com/api"
DEFAULT_HTTP_TIMEOUT = 15
MAX_BLOCK_TEXT = 2800
RECENT_UNANSWERED_WINDOW_SECONDS = 600.0
ACTION_APPROVE_ONCE = "clauz3_approve_once"
ACTION_APPROVE_REMEMBER = "clauz3_approve_remember"
ACTION_REJECT = "clauz3_reject"
MAX_MESSAGE_TEXT = 3500

logger = logging.getLogger(__name__)


class SlackBridgeError(RuntimeError):
    """Raised when a Slack Web API or Socket Mode call fails."""


@dataclass(frozen=True)
class SlackThreadTarget:
    """A Slack channel and thread timestamp receiving turn output and cards."""

    channel: str
    thread_ts: str | None = None


def slack_api_post(
    method: str,
    token: str,
    payload: dict[str, Any] | None = None,
    *,
    api_base: str = DEFAULT_SLACK_API_BASE,
) -> dict[str, Any]:
    """Call a Slack Web API method with a JSON POST body and return the parsed dict."""
    url = f"{api_base.rstrip('/')}/{method.lstrip('/')}"
    body = json.dumps(payload or {}).encode("utf-8")
    req = Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "clauz3-slack-bridge/0.1",
        },
    )
    return _execute_slack_request(method, req)


def slack_api_get(
    method: str,
    token: str,
    params: dict[str, Any] | None = None,
    *,
    api_base: str = DEFAULT_SLACK_API_BASE,
) -> dict[str, Any]:
    """Call a Slack Web API method with URL query parameters and return the dict."""
    url = f"{api_base.rstrip('/')}/{method.lstrip('/')}"
    if params:
        clean = {k: str(v) for k, v in params.items() if v is not None}
        if clean:
            url = f"{url}?{urlencode(clean)}"
    req = Request(
        url,
        method="GET",
        headers={
            "Authorization": f"Bearer {token}",
            "User-Agent": "clauz3-slack-bridge/0.1",
        },
    )
    return _execute_slack_request(method, req)


def _execute_slack_request(method: str, req: Request) -> dict[str, Any]:
    try:
        with urlopen(req, timeout=DEFAULT_HTTP_TIMEOUT) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except (HTTPError, URLError, HTTPClientError, TimeoutError, OSError) as exc:
        raise SlackBridgeError(f"Slack {method} request failed: {exc}") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise SlackBridgeError(f"Slack {method} returned non-JSON response") from exc
    if not isinstance(data, dict) or data.get("ok") is not True:
        err = (
            data.get("error", "unknown_error") if isinstance(data, dict) else "invalid"
        )
        raise SlackBridgeError(f"Slack {method} failed: {err}")
    return data


def strip_bot_mention(text: str, bot_user_id: str) -> str:
    """Remove leading ``<@BOT_ID>`` mention markers from ``text``."""
    pattern = rf"^\s*(?:<@{re.escape(bot_user_id)}>\s*[:,-]?\s*)+"
    cleaned = re.sub(pattern, "", text).strip()
    return cleaned


def parse_text_approval_decision(text: str) -> tuple[Decision, str] | None:
    """Parse a reply such as ``approve``, ``always``, or ``reject``.

    Only explicit decision words count, so ordinary chat ("ok", "yes", "no")
    is never mistaken for a decision.

    >>> parse_text_approval_decision("Approve.")[0].name
    'APPROVED_ONCE'
    >>> parse_text_approval_decision("ok") is None
    True
    """
    normalized = text.strip().lower().rstrip(".!")
    if normalized in {"approve", "approved", "approve once", "allow once"}:
        return (Decision.APPROVED_ONCE, "✅ *Approved once*")
    if normalized in {"always", "always allow", "always approve"}:
        return (Decision.APPROVED_REMEMBER, "✅ *Always allowed*")
    if normalized in {"reject", "rejected", "deny"}:
        return (Decision.REJECTED, "❌ *Rejected*")
    return None


def split_message(text: str, limit: int = MAX_MESSAGE_TEXT) -> list[str]:
    r"""Split ``text`` into Slack-sized pieces, preferring line breaks.

    >>> split_message("a\nb\nc", limit=3)
    ['a\nb', 'c']
    >>> split_message("abcdef", limit=4)
    ['abcd', 'ef']
    """
    pieces: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit + 1)
        if cut <= 0:
            cut = limit
        pieces.append(text[:cut])
        text = text[cut:].lstrip("\n")
    if text:
        pieces.append(text)
    return pieces


def build_approval_blocks(
    record: dict[str, Any],
    *,
    decided_label: str | None = None,
    interactive: bool = True,
) -> list[dict[str, Any]]:
    """Build Slack Block Kit blocks for a pending or decided approval request."""
    request_id = str(record.get("request_id", ""))
    target = str(record.get("target", "main"))
    guarantees = record.get("guarantees")
    guarantee_list = (
        [str(g) for g in guarantees] if isinstance(guarantees, list) else []
    )
    descriptions = record.get("contract_descriptions")
    desc_map = descriptions if isinstance(descriptions, dict) else {}

    bullet_lines: list[str] = []
    for expr in guarantee_list:
        human = desc_map.get(expr)
        if isinstance(human, str) and human.strip():
            bullet_lines.append(f"• *{human.strip()}*\n  `{expr}`")
        else:
            bullet_lines.append(f"• `{expr}`")
    if not bullet_lines:
        bullet_lines.append("• _(no guarantees declared)_")

    summary_text = f"*🔒 Clauz3 Proof Awaiting Approval* (`{target}`)\n" + "\n".join(
        bullet_lines
    )
    if len(summary_text) > MAX_BLOCK_TEXT:
        summary_text = summary_text[: MAX_BLOCK_TEXT - 20] + "\n…"

    blocks: list[dict[str, Any]] = [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": summary_text},
        }
    ]

    program = str(record.get("program", "")).strip()
    if program:
        snippet = program
        if len(snippet) > 1800:
            snippet = snippet[:1780] + "\n# ..."
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"```python\n{snippet}\n```",
                },
            }
        )

    if decided_label is not None:
        blocks.append(
            {
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": decided_label}],
            }
        )
        return blocks

    if interactive:
        elements: list[dict[str, Any]] = [
            {
                "type": "button",
                "text": {"type": "plain_text", "text": "Approve Once"},
                "style": "primary",
                "action_id": ACTION_APPROVE_ONCE,
                "value": request_id,
            }
        ]
        if record.get("profile_eligible") is True:
            elements.append(
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Always Allow"},
                    "action_id": ACTION_APPROVE_REMEMBER,
                    "value": request_id,
                }
            )
        elements.append(
            {
                "type": "button",
                "text": {"type": "plain_text", "text": "Reject"},
                "style": "danger",
                "action_id": ACTION_REJECT,
                "value": request_id,
            }
        )
        blocks.append(
            {
                "type": "actions",
                "block_id": f"clauz3_approval:{request_id}",
                "elements": elements,
            }
        )

    always_hint = (
        ", `always` (always allow this contract)"
        if record.get("profile_eligible") is True
        else ""
    )
    blocks.append(
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "👉 *Reply in this thread:* "
                    f"`approve` (allow once){always_hint}, or `reject`"
                ),
            },
        }
    )
    return blocks


class SlackSocketBridge:
    """Bridge between Slack (Socket Mode + channel poller) and a Clauz3 Conversation."""

    def __init__(
        self,
        *,
        app_token: str | None,
        bot_token: str,
        operator_user_id: str,
        get_conversation: Callable[[], Any],
        start_conversation: Callable[[], Awaitable[None]],
        new_conversation: Callable[[], Awaitable[None]],
        list_requests: Callable[[], list[dict[str, Any]]],
        decide_request: Callable[[str, Decision], dict[str, Any]],
        api_base: str = DEFAULT_SLACK_API_BASE,
    ) -> None:
        self.app_token = app_token
        self.bot_token = bot_token
        self.operator_user_id = operator_user_id
        self.get_conversation = get_conversation
        self.start_conversation = start_conversation
        self.new_conversation = new_conversation
        self.list_requests = list_requests
        self.decide_request = decide_request
        self.api_base = api_base

        self.bot_user_id: str = ""
        self.active_target: SlackThreadTarget | None = None
        self.active_threads: set[tuple[str, str]] = set()
        self.seen_events: set[tuple[str, str]] = set()
        self.initialized_channels: set[str] = set()
        self.member_channels: list[str] = []
        self._last_channel_refresh: float = 0.0
        self.turn_chunks: list[str] = []
        # request_id -> (channel, card ts, record) for cards still pending.
        self.posted_cards: dict[str, tuple[str, str, dict[str, Any]]] = {}
        # Pending requests the operator was told about without a card.
        self.uncarded_notices: set[str] = set()
        self._cards_lock = asyncio.Lock()
        self._dm_channel: str | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._closed = False

    async def _api(
        self,
        method: str,
        payload: dict[str, Any] | None = None,
        *,
        token: str | None = None,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            slack_api_post,
            method,
            token or self.bot_token,
            payload,
            api_base=self.api_base,
        )

    async def _api_get(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        token: str | None = None,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            slack_api_get,
            method,
            token or self.bot_token,
            params,
            api_base=self.api_base,
        )

    async def _post_message(
        self,
        target: SlackThreadTarget,
        text: str,
        *,
        blocks: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"channel": target.channel, "text": text}
        if target.thread_ts:
            payload["thread_ts"] = target.thread_ts
        if blocks is not None:
            payload["blocks"] = blocks
        return await self._api("chat.postMessage", payload)

    async def _approval_channel(self) -> str | None:
        """The operator's direct-message channel, the only place cards go.

        Cards carry program source and decision buttons, so they are never
        posted to a shared channel, even when the DM cannot be opened.
        """
        if self._dm_channel is None:
            try:
                res = await self._api(
                    "conversations.open", {"users": self.operator_user_id}
                )
            except SlackBridgeError as exc:
                logger.warning("Cannot open a Slack DM with the operator: %s", exc)
                return None
            channel_obj = res.get("channel")
            if isinstance(channel_obj, dict) and isinstance(channel_obj.get("id"), str):
                self._dm_channel = channel_obj["id"]
        return self._dm_channel

    async def _post_text(self, target: SlackThreadTarget, text: str) -> None:
        for piece in split_message(text):
            await self._post_message(target, piece)

    async def handle_conversation_event(self, message: dict[str, Any]) -> None:
        """Process an event published by the active Clauz3 Conversation."""
        method = message.get("method")
        if method == "session/update":
            params = message.get("params")
            update = params.get("update") if isinstance(params, dict) else None
            if (
                isinstance(update, dict)
                and update.get("sessionUpdate") == "agent_message_chunk"
            ):
                content = update.get("content")
                if isinstance(content, dict) and isinstance(content.get("text"), str):
                    self.turn_chunks.append(content["text"])
        elif method == "clauz3/turn_end":
            text = "".join(self.turn_chunks).strip()
            self.turn_chunks.clear()
            target = self.active_target
            if target is not None and text:
                await self._post_text(target, text)
        elif method == "clauz3/notice":
            params = message.get("params")
            notice = params.get("text") if isinstance(params, dict) else None
            target = self.active_target
            if target is not None and isinstance(notice, str) and notice.strip():
                await self._post_text(target, f"ℹ️ {notice.strip()}")
        elif method == "clauz3/state":
            params = message.get("params")
            if isinstance(params, dict):
                err = params.get("error")
                if (
                    isinstance(err, str)
                    and err.strip()
                    and self.active_target is not None
                ):
                    target = self.active_target
                    self.active_target = None
                    self.turn_chunks.clear()
                    await self._post_text(target, f"⚠️ {err.strip()}")
            await self.sync_approval_cards()

    async def sync_approval_cards(self) -> None:
        """Post cards for pending approvals and update decided ones.

        The poll loop and the conversation forwarder both call this, so the
        lock keeps one request from being carded twice.
        """
        async with self._cards_lock:
            for record in self.list_requests():
                request_id = str(record.get("request_id", ""))
                if not request_id:
                    continue
                status = str(record.get("status", ""))
                if status == "pending":
                    if request_id not in self.posted_cards:
                        await self._post_card(request_id, record)
                elif request_id in self.posted_cards:
                    channel, ts, saved_record = self.posted_cards.pop(request_id)
                    label = {
                        "approved": "✅ *Approved*",
                        "denied": "❌ *Rejected*",
                    }.get(status, f"ℹ️ *Status: {status}*")
                    await self._update_card(channel, ts, saved_record, label)

    async def _post_card(self, request_id: str, record: dict[str, Any]) -> None:
        channel = await self._approval_channel()
        if channel is None:
            if request_id not in self.uncarded_notices and self.active_target:
                self.uncarded_notices.add(request_id)
                await self._post_message(
                    self.active_target,
                    "⚠️ A proof is awaiting approval, but Clauz3 could not open "
                    "a direct message with you (the bot needs the `im:write` "
                    "scope). Decide it in the web UI.",
                )
            return
        resp = await self._post_message(
            SlackThreadTarget(channel=channel),
            f"Clauz3 proof awaiting approval ({record.get('target', 'main')})",
            blocks=build_approval_blocks(record),
        )
        ts = resp.get("ts")
        if isinstance(ts, str) and ts:
            # Text decisions count only as replies in this card's own thread.
            self.posted_cards[request_id] = (channel, ts, record)
            self.active_threads.add((channel, ts))

    async def _update_card(
        self, channel: str, ts: str, record: dict[str, Any], label: str
    ) -> None:
        await self._api(
            "chat.update",
            {
                "channel": channel,
                "ts": ts,
                "text": label,
                "blocks": build_approval_blocks(record, decided_label=label),
            },
        )

    def _card_for_thread(self, channel: str, thread_ts: str) -> str | None:
        for request_id, (card_channel, card_ts, _) in self.posted_cards.items():
            if (card_channel, card_ts) == (channel, thread_ts):
                return request_id
        return None

    async def _decide(self, request_id: str, decision: Decision, label: str) -> None:
        """Record ``decision`` for ``request_id`` and mark its card decided."""
        async with self._cards_lock:
            card = self.posted_cards.get(request_id)
            try:
                self.decide_request(request_id, decision)
            except HTTPException as exc:
                if card is not None:
                    channel, ts, _ = card
                    await self._post_message(
                        SlackThreadTarget(channel=channel, thread_ts=ts),
                        f"⚠️ Could not record the decision: {exc.detail}",
                    )
                return
            if card is not None:
                del self.posted_cards[request_id]
                channel, ts, saved_record = card
                await self._update_card(channel, ts, saved_record, label)

    async def handle_socket_envelope(self, envelope: dict[str, Any]) -> None:
        """Handle one decoded Socket Mode envelope after acknowledging it."""
        env_type = envelope.get("type")
        payload = envelope.get("payload")
        if not isinstance(payload, dict):
            return
        if env_type == "events_api":
            event = payload.get("event")
            if isinstance(event, dict):
                await self._handle_slack_event(event)
        elif env_type == "interactive":
            await self._handle_interactive(payload)

    async def _handle_slack_event(self, event: dict[str, Any]) -> None:
        if event.get("bot_id") or event.get("subtype"):
            return
        user = str(event.get("user", ""))
        if not user or user == self.bot_user_id:
            return
        # Fail closed: only the configured operator can drive the Clauz3 session.
        if user != self.operator_user_id:
            return

        event_type = str(event.get("type", "message"))
        channel = str(event.get("channel", ""))
        ts = str(event.get("ts", ""))
        thread_ts = str(event.get("thread_ts") or ts)
        channel_type = str(event.get("channel_type", ""))
        raw_text = str(event.get("text", "")).strip()
        if not channel or not ts or not raw_text:
            return

        if (channel, ts) in self.seen_events:
            return

        prompt = (
            strip_bot_mention(raw_text, self.bot_user_id)
            if self.bot_user_id
            else raw_text
        )

        # A reply in a card's thread decides that card's request and is
        # never sent to the agent.
        card_request = (
            self._card_for_thread(channel, thread_ts) if thread_ts != ts else None
        )
        if card_request is not None:
            self.seen_events.add((channel, ts))
            parsed = parse_text_approval_decision(prompt)
            if parsed is None:
                await self._post_message(
                    SlackThreadTarget(channel=channel, thread_ts=thread_ts),
                    "Reply `approve`, `always`, or `reject` to decide this proof.",
                )
                return
            decision, base_label = parsed
            await self._decide(card_request, decision, f"{base_label} by <@{user}>")
            return

        is_mention = event_type == "app_mention" or (
            bool(self.bot_user_id) and f"<@{self.bot_user_id}>" in raw_text
        )
        is_dm = channel_type == "im" or channel.startswith("D")
        is_tracked_thread = (channel, thread_ts) in self.active_threads
        if not (is_mention or is_dm or is_tracked_thread):
            return

        self.seen_events.add((channel, ts))
        if not prompt:
            return

        target = SlackThreadTarget(channel=channel, thread_ts=thread_ts)
        self.active_threads.add((channel, thread_ts))

        lowered = prompt.lower().strip().rstrip("?.!")
        conv = self.get_conversation()
        if lowered in {"stop", "cancel"}:
            await conv.close()
            self.active_target = None
            self.turn_chunks.clear()
            await self._post_message(target, "🛑 Stopped the current conversation.")
            return
        if lowered in {"new", "reset"}:
            try:
                await self.new_conversation()
            except ValueError as exc:
                await self._post_message(target, f"⚠️ {exc}")
                return
            self.active_target = target
            self.turn_chunks.clear()
            await self._post_message(target, "✨ Started a new Clauz3 conversation.")
            return
        if lowered == "status":
            state = conv.state()
            libs = ", ".join(state.get("libraries", [])) or "none"
            busy = "busy" if state.get("busy") else "idle"
            lines = [
                f"*Workspace:* `{state.get('cwd')}`",
                f"*Status:* `{busy}` (turn {state.get('turn', 0)})",
                f"*Libraries:* `{libs}`",
            ]
            await self._post_message(target, "\n".join(lines))
            return

        try:
            await self.start_conversation()
            conv = self.get_conversation()
            self.active_target = target
            self.turn_chunks.clear()
            conv.submit(prompt)
        except ValueError as exc:
            await self._post_message(target, f"⚠️ {exc}")

    async def _handle_interactive(self, payload: dict[str, Any]) -> None:
        if payload.get("type") != "block_actions":
            return
        user_obj = payload.get("user")
        user_id = user_obj.get("id") if isinstance(user_obj, dict) else None
        if not isinstance(user_id, str) or user_id != self.operator_user_id:
            return

        actions = payload.get("actions")
        if not isinstance(actions, list) or not actions:
            return
        action = actions[0]
        if not isinstance(action, dict):
            return
        action_id = str(action.get("action_id", ""))
        request_id = str(action.get("value", ""))
        if not request_id:
            return

        decision_map: dict[str, tuple[Decision, str]] = {
            ACTION_APPROVE_ONCE: (
                Decision.APPROVED_ONCE,
                f"✅ *Approved once* by <@{user_id}>",
            ),
            ACTION_APPROVE_REMEMBER: (
                Decision.APPROVED_REMEMBER,
                f"✅ *Always allowed* by <@{user_id}>",
            ),
            ACTION_REJECT: (
                Decision.REJECTED,
                f"❌ *Rejected* by <@{user_id}>",
            ),
        }
        if action_id not in decision_map:
            return
        decision, label = decision_map[action_id]
        await self._decide(request_id, decision, label)

    async def _refresh_member_channels(self) -> None:
        now = time.monotonic()
        if self.member_channels and now - self._last_channel_refresh < 30.0:
            return
        self._last_channel_refresh = now
        try:
            data = await self._api_get(
                "conversations.list",
                {
                    "types": "public_channel,private_channel",
                    "exclude_archived": "true",
                    "limit": 100,
                },
            )
        except SlackBridgeError:
            return
        channels = data.get("channels")
        if not isinstance(channels, list):
            return
        joined: list[str] = []
        for ch in channels:
            if isinstance(ch, dict) and ch.get("is_member") is True:
                cid = ch.get("id")
                if isinstance(cid, str) and cid:
                    joined.append(cid)
        self.member_channels = joined

    async def poll_channels_once(self) -> None:
        """Poll joined channels and active threads for new mentions or replies."""
        if not self.bot_user_id:
            return
        await self._refresh_member_channels()
        now_epoch = time.time()
        for cid in self.member_channels:
            try:
                hist = await self._api_get(
                    "conversations.history", {"channel": cid, "limit": 6}
                )
            except SlackBridgeError:
                continue
            raw_msgs = hist.get("messages")
            if not isinstance(raw_msgs, list):
                continue
            msgs = [m for m in reversed(raw_msgs) if isinstance(m, dict)]
            if cid not in self.initialized_channels:
                self.initialized_channels.add(cid)
                # Mark historical messages as seen, except the latest unanswered
                # operator @mention sent within the recent window.
                unanswered_idx: int | None = None
                for idx, m in enumerate(msgs):
                    text = str(m.get("text", ""))
                    user = str(m.get("user", ""))
                    ts_str = str(m.get("ts", "0"))
                    try:
                        ts_val = float(ts_str)
                    except ValueError:
                        ts_val = 0.0
                    if (
                        user == self.operator_user_id
                        and f"<@{self.bot_user_id}>" in text
                        and now_epoch - ts_val <= RECENT_UNANSWERED_WINDOW_SECONDS
                        and int(m.get("reply_count", 0) or 0) == 0
                    ):
                        unanswered_idx = idx
                    elif user == self.bot_user_id:
                        unanswered_idx = None
                for idx, m in enumerate(msgs):
                    ts_str = str(m.get("ts", ""))
                    if ts_str and idx != unanswered_idx:
                        self.seen_events.add((cid, ts_str))

            for m in msgs:
                ts_str = str(m.get("ts", ""))
                if not ts_str or (cid, ts_str) in self.seen_events:
                    continue
                await self._handle_slack_event({**m, "channel": cid})

        for cid, thread_ts in tuple(self.active_threads):
            try:
                rep = await self._api_get(
                    "conversations.replies",
                    {"channel": cid, "ts": thread_ts, "limit": 10},
                )
            except SlackBridgeError:
                continue
            raw_replies = rep.get("messages")
            if not isinstance(raw_replies, list):
                continue
            for m in raw_replies:
                if not isinstance(m, dict):
                    continue
                ts_str = str(m.get("ts", ""))
                if not ts_str or (cid, ts_str) in self.seen_events:
                    continue
                await self._handle_slack_event(
                    {**m, "channel": cid, "thread_ts": thread_ts}
                )

    async def _poll_loop(self) -> None:
        # One failed iteration (a Slack outage, a refused command) must not end
        # polling for the rest of the session, so each is logged and retried.
        while not self._closed:
            try:
                await self.sync_approval_cards()
                await self.poll_channels_once()
                await self.sync_approval_cards()
            except Exception:
                logger.exception("Slack poll failed; retrying")
                await asyncio.sleep(5.0)
            await asyncio.sleep(1.0)

    async def run_forever(self) -> None:
        """Connect to Slack Socket Mode and poll joined channels until closed."""
        try:
            auth = await self._api("auth.test")
            self.bot_user_id = str(auth.get("user_id", ""))
        except SlackBridgeError as exc:
            logger.warning("Slack bridge not started: %s", exc)
            return

        poll_task = asyncio.create_task(self._poll_loop())
        self._tasks.append(poll_task)
        try:
            if not self.app_token:
                await poll_task
                return
            while not self._closed:
                try:
                    conn = await self._api(
                        "apps.connections.open", token=self.app_token
                    )
                    wss_url = conn.get("url")
                    if not isinstance(wss_url, str) or not wss_url.startswith("wss://"):
                        await asyncio.sleep(5.0)
                        continue
                    async with websockets.connect(wss_url) as ws:
                        async for raw in ws:
                            if self._closed:
                                break
                            if not isinstance(raw, str):
                                continue
                            try:
                                envelope = json.loads(raw)
                            except ValueError:
                                continue
                            if not isinstance(envelope, dict):
                                continue
                            if envelope.get("type") == "disconnect":
                                break
                            envelope_id = envelope.get("envelope_id")
                            if isinstance(envelope_id, str) and envelope_id:
                                await ws.send(json.dumps({"envelope_id": envelope_id}))
                            try:
                                await self.handle_socket_envelope(envelope)
                            except SlackBridgeError:
                                logger.exception("Slack event handling failed")
                except asyncio.CancelledError:
                    raise
                except Exception:
                    if not self._closed:
                        logger.exception("Slack Socket Mode connection failed")
                        await asyncio.sleep(3.0)
        finally:
            poll_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await poll_task

    async def close(self) -> None:
        self._closed = True
        for task in tuple(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()


def resolve_slack_bridge_config(
    *, api_base: str = DEFAULT_SLACK_API_BASE
) -> tuple[str | None, str, str] | None:
    """Return ``(app_token, bot_token, operator_user_id)`` when configured.

    Requires ``SLACK_BOT_TOKEN`` (``xoxb-...``) and either
    ``SLACK_OPERATOR_USER_ID`` or ``SLACK_USER_TOKEN`` (``xoxp-...``).
    ``SLACK_APP_TOKEN`` (``xapp-...``) enables Socket Mode push when present.
    """
    bot_token = get_credential("SLACK_BOT_TOKEN")
    if not bot_token or not bot_token.startswith("xoxb-"):
        return None
    app_token = get_credential("SLACK_APP_TOKEN")
    if app_token and not app_token.startswith("xapp-"):
        app_token = None
    operator_id = get_credential("SLACK_OPERATOR_USER_ID")
    if operator_id:
        return (app_token, bot_token, operator_id)
    user_token = get_credential("SLACK_USER_TOKEN")
    if not user_token:
        return None
    try:
        auth = slack_api_post("auth.test", user_token, api_base=api_base)
    except SlackBridgeError:
        return None
    uid = auth.get("user_id")
    if not isinstance(uid, str) or not uid:
        return None
    return (app_token, bot_token, uid)
