"""Slack Socket Mode ingress, channel history poller, and Block Kit approval bridge.

Connects outbound to Slack's Socket Mode WebSocket using ``SLACK_APP_TOKEN``
(``xapp-...``) and ``SLACK_BOT_TOKEN`` (``xoxb-...``) when configured in the
Clauz3 credential store or environment. Socket Mode delivers only the events
the app subscribes to (``app_mention``, ``message.im``, ``message.channels``,
``message.groups``). Without an app token, or while the socket is down, the
bridge polls card threads, the operator DM and joined channels with
``conversations.history`` / ``conversations.replies`` instead.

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
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from http.client import HTTPException as HTTPClientError
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import websockets
from fastapi import HTTPException

from clauz3.approvals.decisions import Decision
from clauz3.approvals.descriptions import (
    COVERAGE_LABEL,
    coverage_detail,
    coverage_severity,
)
from clauz3.credentials import get_credential

DEFAULT_SLACK_API_BASE = "https://slack.com/api"
DEFAULT_HTTP_TIMEOUT = 15
MAX_BLOCK_TEXT = 2800
RECENT_UNANSWERED_WINDOW_SECONDS = 600.0
ACTION_APPROVE_ONCE = "clauz3_approve_once"
ACTION_APPROVE_REMEMBER = "clauz3_approve_remember"
ACTION_REJECT = "clauz3_reject"
MAX_MESSAGE_TEXT = 3500
POLL_INTERVAL_SECONDS = 5.0
THREAD_IDLE_SECONDS = 900.0

logger = logging.getLogger(__name__)


#: Card fields a Slack decision is bound to; the service refuses the decision
#: if any differs from the live record.
SHOWN_FIELDS = ("program", "program_sha256", "guarantees", "target", "coverage")


class DecideRequest(Protocol):
    def __call__(
        self,
        request_id: str,
        decision: Decision,
        /,
        *,
        shown: Mapping[str, object],
    ) -> dict[str, Any]: ...


class SlackBridgeError(RuntimeError):
    """Raised when a Slack Web API or Socket Mode call fails."""


class SlackRateLimited(SlackBridgeError):
    """Slack answered 429; wait ``retry_after`` seconds before polling again."""

    def __init__(self, method: str, retry_after: float) -> None:
        super().__init__(f"Slack {method} rate limited; retry in {retry_after:g}s")
        self.retry_after = retry_after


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
    except HTTPError as exc:
        if exc.code == 429:
            retry_after = exc.headers.get("Retry-After", "")
            raise SlackRateLimited(
                method, float(retry_after) if retry_after.isdigit() else 30.0
            ) from exc
        raise SlackBridgeError(f"Slack {method} request failed: {exc}") from exc
    except (URLError, HTTPClientError, TimeoutError, OSError) as exc:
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


def _ts_key(ts: str) -> float:
    try:
        return float(ts)
    except ValueError:
        return 0.0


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
            # A hard cut must not split an escaped entity such as &amp;.
            cut = len(_cut(text, limit)) or limit
        pieces.append(text[:cut])
        text = text[cut:].lstrip("\n")
    if text:
        pieces.append(text)
    return pieces


MAX_PROGRAM_SNIPPET = 1800


def slack_to_plain(text: str) -> str:
    """Decode Slack's message markup into the text the operator typed.

    >>> slack_to_plain("see <#C1|general> and <https://x.io|docs> &amp; <@U1>")
    'see #general and docs (https://x.io) & @U1'
    """

    def link(match: re.Match[str]) -> str:
        target, _, label = match.group(1).partition("|")
        if target.startswith("#"):
            return f"#{label or target[1:]}"
        if target.startswith(("@", "!")):
            return label or target
        return f"{label} ({target})" if label else target

    decoded = re.sub(r"<([^<>]+)>", link, text)
    return decoded.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def mrkdwn_escape(text: object) -> str:
    """Escape the characters Slack mrkdwn treats as control sequences.

    Untrusted text (programs, guarantees, agent output) must not be able to
    write ``<!channel>``, a mention, or a link into the operator's view.

    >>> mrkdwn_escape("<!channel> & <@U1>")
    '&lt;!channel&gt; &amp; &lt;@U1&gt;'
    """
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def inline_code(text: object) -> str:
    """Untrusted text as inline code that a backtick cannot close.

    >>> inline_code("a`b")
    '`aˋb`'
    """
    return f"`{mrkdwn_escape(text).replace('`', 'ˋ')}`"


def _code_block(text: str) -> str:
    """Escaped text for a ``` fence, with any fence inside it broken up."""
    return mrkdwn_escape(text).replace("```", "``\u200b`")


def _cut(text: str, limit: int) -> str:
    """Cut escaped text to ``limit`` without leaving half an entity."""
    return re.sub(r"&[a-z]*$", "", text[:limit])


def _guarantee_lines(record: dict[str, Any]) -> list[str]:
    guarantees = record.get("guarantees")
    descriptions = record.get("contract_descriptions")
    desc_map = descriptions if isinstance(descriptions, dict) else {}
    lines: list[str] = []
    for expr in guarantees if isinstance(guarantees, list) else []:
        # Same shape the web UI reads: {"text": ..., "symbol": ..., ...}.
        details = desc_map.get(str(expr))
        human = details.get("text") if isinstance(details, dict) else None
        if isinstance(human, str) and human.strip():
            lines.append(f"• *{mrkdwn_escape(human.strip())}*\n  {inline_code(expr)}")
        else:
            lines.append(f"• {inline_code(expr)}")
    return lines or ["• _(no guarantees declared)_"]


def _warning_lines(record: dict[str, Any]) -> list[str]:
    """What the web UI flags before a decision: coverage gaps, mocks, profile."""
    coverage = record.get("coverage")
    entries = (
        [e for e in coverage if isinstance(e, dict)]
        if isinstance(coverage, list)
        else []
    )
    lines = [
        f"⚠️ *{mrkdwn_escape(entry.get('domain', '?'))}* — "
        + mrkdwn_escape(
            f"{COVERAGE_LABEL.get(str(entry.get('status')), entry.get('status'))}"
            f"{coverage_detail(entry)}"
        )
        for entry in sorted(entries, key=coverage_severity, reverse=True)
        if entry.get("status") != "covered"
    ]
    mocks = record.get("library_mock_declarations")
    declared = mocks.get("declared_mock") if isinstance(mocks, dict) else None
    if isinstance(declared, list) and declared:
        names = ", ".join(inline_code(name) for name in declared)
        lines.append(f"🧪 Includes simulated tools: {names}")
    if record.get("approvals_paused"):
        lines.append("⏸️ Automatic approvals are paused in this conversation.")
    if isinstance(record.get("profile_error"), str):
        lines.append(f"⚠️ {mrkdwn_escape(record['profile_error'])}")
    return lines


def _card_texts(record: dict[str, Any]) -> tuple[str, str, str, bool]:
    """The card's summary, warnings and program, each cut to fit, and whether
    anything was cut. The truncation flag is measured on exactly what is shown.
    """
    target = inline_code(record.get("target", "main"))
    summary = f"*🔒 Clauz3 Proof Awaiting Approval* ({target})\n" + "\n".join(
        _guarantee_lines(record)
    )
    warnings = "\n".join(_warning_lines(record))
    program = _code_block(str(record.get("program", "")).strip())
    truncated = (
        len(summary) > MAX_BLOCK_TEXT
        or len(warnings) > MAX_BLOCK_TEXT
        or len(program) > MAX_PROGRAM_SNIPPET
    )
    if len(summary) > MAX_BLOCK_TEXT:
        summary = _cut(summary, MAX_BLOCK_TEXT - 2) + "\n…"
    if len(warnings) > MAX_BLOCK_TEXT:
        warnings = _cut(warnings, MAX_BLOCK_TEXT - 2) + "\n…"
    return summary, warnings, _cut(program, MAX_PROGRAM_SNIPPET), truncated


def can_remember_from_slack(record: dict[str, Any]) -> bool:
    """Offer "Always" only when the card shows the whole request.

    >>> can_remember_from_slack({"profile_eligible": True, "program": "pass"})
    True
    >>> can_remember_from_slack({"profile_eligible": True, "program": "x" * 5000})
    False
    """
    return record.get("profile_eligible") is True and not _card_texts(record)[3]


def build_approval_blocks(
    record: dict[str, Any],
    *,
    decided_label: str | None = None,
    interactive: bool = True,
) -> list[dict[str, Any]]:
    """Build Slack Block Kit blocks for a pending or decided approval request.

    ``interactive`` adds buttons; only Socket Mode can deliver their clicks.
    """
    request_id = str(record.get("request_id", ""))
    summary, warnings, program, truncated = _card_texts(record)
    blocks: list[dict[str, Any]] = [
        {"type": "section", "text": {"type": "mrkdwn", "text": summary}}
    ]
    if warnings:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": warnings}})
    if program:
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"```python\n{program}\n```"},
            }
        )
    if truncated:
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": "✂️ *Truncated.* Review the full request in the "
                        "web UI; it can only be remembered from there.",
                    }
                ],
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
        if can_remember_from_slack(record):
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

    blocks.append(
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "👉 *Or reply in this thread:* `approve` (allow once) or "
                    "`reject`. Remembering needs the button or the web UI."
                    if interactive
                    else "👉 *Reply in this thread:* `approve` (allow once) or "
                    "`reject`. To remember a decision, use the web UI."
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
        decide_request: DecideRequest,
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
        # Threads polled for replies -> when they were last active (monotonic).
        self.active_threads: dict[tuple[str, str], float] = {}
        self._socket_connected = False
        self._backoff_until: dict[tuple[str, str, str], float] = {}
        self._history_cursor: dict[str, str] = {}
        # (turn, text) of the prompt the bridge submitted; only that turn's
        # output is mirrored to ``active_target``.
        self._slack_turn: tuple[int, str] | None = None
        self.seen_events: set[tuple[str, str]] = set()
        self.initialized_channels: set[str] = set()
        self.member_channels: list[str] = []
        self._last_channel_refresh: float = 0.0
        self.turn_chunks: list[str] = []
        # request_id -> (channel, card ts, record) for cards still pending.
        self.posted_cards: dict[str, tuple[str, str, dict[str, Any]]] = {}
        # Pending requests the operator was told about without a card.
        self.uncarded_notices: set[str] = set()
        # (channel, card ts) -> request_id for every card ever posted, so a
        # late reply in a decided card's thread is never taken as a prompt.
        self.card_threads: dict[tuple[str, str], str] = {}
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
        elif method == "clauz3/user":
            params = message.get("params")
            started = (
                (params.get("turn"), params.get("text"))
                if isinstance(params, dict)
                else None
            )
            self.turn_chunks.clear()
            if started != self._slack_turn:
                # A browser turn, or a Slack turn that was interrupted: stop
                # mirroring until the next Slack prompt.
                self.active_target = None
            self._slack_turn = None
        elif method == "clauz3/turn_end":
            text = "".join(self.turn_chunks).strip()
            self.turn_chunks.clear()
            # Only the turn a Slack prompt started is mirrored; later turns from
            # the browser stay out of Slack.
            target, self.active_target = self.active_target, None
            if target is not None and text:
                await self._post_text(target, mrkdwn_escape(text))
        elif method == "clauz3/notice":
            params = message.get("params")
            notice = params.get("text") if isinstance(params, dict) else None
            target = self.active_target
            if target is not None and isinstance(notice, str) and notice.strip():
                await self._post_text(target, f"ℹ️ {mrkdwn_escape(notice.strip())}")
        elif method == "clauz3/state":
            params = message.get("params")
            if isinstance(params, dict) and params.get("ended"):
                # Stopped (perhaps from the browser): nothing more belongs to
                # the Slack turn, including the next conversation's notices.
                self.active_target = None
                self._slack_turn = None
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
                    await self._post_text(target, f"⚠️ {mrkdwn_escape(err.strip())}")
            await self.sync_approval_cards()

    async def sync_approval_cards(self) -> None:
        """Post cards for pending approvals and update decided ones.

        The poll loop and the conversation forwarder both call this, so the
        lock keeps one request from being carded twice.
        """
        async with self._cards_lock:
            # The hooks take the approval service's lock and may do SQLite and
            # signing work, so they run off the event loop.
            records = await asyncio.to_thread(self.list_requests)
            listed = {str(record.get("request_id", "")) for record in records}
            # A workspace switch drops its requests; close their cards.
            for request_id in [r for r in self.posted_cards if r not in listed]:
                channel, ts, saved_record = self.posted_cards.pop(request_id)
                self.active_threads.pop((channel, ts), None)
                await self._update_card(
                    channel, ts, saved_record, "ℹ️ *Cancelled* (workspace switched)"
                )
            for record in records:
                request_id = str(record.get("request_id", ""))
                if not request_id:
                    continue
                status = str(record.get("status", ""))
                if status == "pending":
                    if request_id not in self.posted_cards:
                        await self._post_card(request_id, record)
                elif request_id in self.posted_cards:
                    channel, ts, saved_record = self.posted_cards.pop(request_id)
                    self.active_threads.pop((channel, ts), None)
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
            blocks=build_approval_blocks(record, interactive=bool(self.app_token)),
        )
        ts = resp.get("ts")
        if isinstance(ts, str) and ts:
            # Text decisions count only as replies in this card's own thread.
            self.posted_cards[request_id] = (channel, ts, record)
            self.card_threads[(channel, ts)] = request_id
            self.active_threads[(channel, ts)] = time.monotonic()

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

    async def _decide(self, request_id: str, decision: Decision, label: str) -> None:
        """Record ``decision`` for ``request_id`` and mark its card decided."""
        async with self._cards_lock:
            card = self.posted_cards.get(request_id)
            if card is None:
                return
            channel, ts, saved_record = card
            thread = SlackThreadTarget(channel=channel, thread_ts=ts)
            truncated = _card_texts(saved_record)[3]
            if decision is not Decision.REJECTED and truncated:
                # The receipt attests the approver saw the whole request.
                await self._post_message(
                    thread,
                    "⚠️ This card is truncated; approve it in the web UI.",
                )
                return
            if decision is Decision.APPROVED_REMEMBER and not can_remember_from_slack(
                saved_record
            ):
                await self._post_message(
                    thread, "⚠️ This request cannot be remembered from Slack."
                )
                return
            # The service checks, under the lock that signs the receipt, that
            # the request is undecided and still matches this card.
            shown = {key: saved_record.get(key) for key in SHOWN_FIELDS}
            try:
                await asyncio.to_thread(
                    partial(self.decide_request, request_id, decision, shown=shown)
                )
            except HTTPException as exc:
                if exc.status_code == 409:
                    del self.posted_cards[request_id]
                    self.active_threads.pop((channel, ts), None)
                await self._post_message(
                    thread,
                    f"⚠️ Could not record the decision: {mrkdwn_escape(exc.detail)}",
                )
                return
            del self.posted_cards[request_id]
            self.active_threads.pop((channel, ts), None)
            try:
                await self._update_card(channel, ts, saved_record, label)
            except SlackBridgeError:
                logger.warning("Decision recorded but the Slack card was not updated")

    async def _handle_card_reply(
        self, request_id: str, text: str, event: dict[str, Any], thread_ts: str
    ) -> None:
        channel = str(event["channel"])
        thread = SlackThreadTarget(channel=channel, thread_ts=thread_ts)
        card = self.posted_cards.get(request_id)
        # Only the thread of the card currently posted for this request counts,
        # not an older card for a request that reused the id.
        if card is None or card[:2] != (channel, thread_ts):
            await self._post_message(thread, "This proof has already been decided.")
            return
        parsed = parse_text_approval_decision(text)
        if parsed is None:
            await self._post_message(
                thread, "Reply `approve` or `reject` to decide this proof."
            )
            return
        decision, base_label = parsed
        if decision is Decision.APPROVED_REMEMBER:
            await self._post_message(
                thread,
                "Remembering a decision needs the *Always Allow* button or the "
                "web UI; reply `approve` to allow it once.",
            )
            return
        user = str(event.get("user", ""))
        await self._decide(request_id, decision, f"{base_label} by <@{user}>")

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
        if event.get("bot_id") or event.get("app_id") or event.get("subtype"):
            return
        user = str(event.get("user", ""))
        if not user or user == self.bot_user_id:
            return
        # Fail closed: only the configured operator can drive the Clauz3 session.
        if user != self.operator_user_id:
            return
        # Defense in depth against a program posting as the operator with a
        # user token: Web API posts carry app_id and, in practice, no
        # client_msg_id, which Slack clients set. Slack does not document
        # client_msg_id as client-only, so buttons remain the stronger path.
        if not event.get("client_msg_id"):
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
        # Every operator message is evaluated once. Polling returns edited text
        # under the original ts, so a later chat.update by a program holding
        # the operator's token must not turn an old message into a prompt.
        self.seen_events.add((channel, ts))
        if event.get("edited"):
            await self._post_message(
                SlackThreadTarget(channel=channel, thread_ts=thread_ts),
                "Edited messages are ignored; send a new message instead.",
            )
            return

        prompt = (
            strip_bot_mention(raw_text, self.bot_user_id)
            if self.bot_user_id
            else raw_text
        )

        # A reply in a card's thread can only decide that card's request; it
        # is never sent to the agent, even after the card is decided.
        card_request = (
            self.card_threads.get((channel, thread_ts)) if thread_ts != ts else None
        )
        if card_request is not None:
            await self._handle_card_reply(card_request, prompt, event, thread_ts)
            return

        is_mention = event_type == "app_mention" or (
            bool(self.bot_user_id) and f"<@{self.bot_user_id}>" in raw_text
        )
        is_dm = channel_type == "im" or channel.startswith("D")
        # Outside a DM every prompt needs a mention, so ordinary replies in a
        # shared thread never reach the agent.
        if not (is_mention or is_dm):
            return
        if not prompt:
            return

        target = SlackThreadTarget(channel=channel, thread_ts=thread_ts)
        self.active_threads[(channel, thread_ts)] = time.monotonic()

        if parse_text_approval_decision(prompt) is not None:
            await self._post_message(
                target, "To decide a proof, reply in its card's thread."
            )
            return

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
                await self._post_message(target, f"⚠️ {mrkdwn_escape(exc)}")
                return
            self.active_target = None
            self.turn_chunks.clear()
            await self._post_message(target, "✨ Started a new Clauz3 conversation.")
            return
        if lowered == "status":
            state = conv.state()
            libs = ", ".join(state.get("libraries", [])) or "none"
            busy = "busy" if state.get("busy") else "idle"
            lines = [
                f"*Workspace:* {inline_code(state.get('cwd'))}",
                f"*Status:* `{busy}` (turn {state.get('turn', 0)})",
                f"*Libraries:* {inline_code(libs)}",
            ]
            await self._post_message(target, "\n".join(lines))
            return

        try:
            await self.start_conversation()
            conv = self.get_conversation()
            turn = conv.turn + 1
            text = slack_to_plain(prompt)
            conv.submit(text)
        except ValueError as exc:
            # A failed startup explains itself better than "not ready".
            reason = self.get_conversation().state().get("error") or exc
            await self._post_message(target, f"⚠️ {mrkdwn_escape(reason)}")
            return
        # Bound only after submit succeeds, to the turn it started.
        self.active_target = target
        self._slack_turn = (turn, text)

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
        channel = payload.get("channel")
        message = payload.get("message")
        if not isinstance(channel, dict) or not isinstance(message, dict):
            return
        clicked = (str(channel.get("id")), str(message.get("ts")))
        card = self.posted_cards.get(request_id)
        if card is None or card[:2] != clicked:
            # Only the card the bridge posted for this request can decide it,
            # not a look-alike message carrying the same request id.
            if clicked in self.card_threads:
                await self._post_message(
                    SlackThreadTarget(*clicked), "This proof has already been decided."
                )
            return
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

    async def _poll_get(
        self, method: str, params: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Fetch for polling, backing off one conversation at a time.

        A 429 on one conversation must not starve the others, so it only
        delays that conversation until Slack's ``Retry-After`` has passed.
        """
        key = (method, str(params.get("channel")), str(params.get("ts", "")))
        if self._backoff_until.get(key, 0.0) > time.monotonic():
            return None
        try:
            return await self._api_get(method, params)
        except SlackRateLimited as exc:
            logger.warning("%s", exc)
            self._backoff_until[key] = time.monotonic() + exc.retry_after
        except SlackBridgeError as exc:
            logger.warning("%s", exc)
        return None

    async def poll_channels_once(self) -> None:
        """Poll card threads, the operator DM, other threads, then channels."""
        if not self.bot_user_id:
            return
        await self._refresh_member_channels()
        now = time.monotonic()
        pending_cards = [(c, t) for c, t, _ in self.posted_cards.values()]
        for key, last_active in tuple(self.active_threads.items()):
            if key not in pending_cards and now - last_active > THREAD_IDLE_SECONDS:
                del self.active_threads[key]
        threads = [
            *pending_cards,
            *(key for key in self.active_threads if key not in pending_cards),
        ]
        # Approvals first: card threads, then DM prompts, then the rest.
        for cid, thread_ts in threads[: len(pending_cards)]:
            await self._poll_thread(cid, thread_ts)
        dm = await self._approval_channel()
        channels = [*([dm] if dm else []), *self.member_channels]
        for cid in dict.fromkeys(channels):
            await self._poll_history(cid)
        for cid, thread_ts in threads[len(pending_cards) :]:
            await self._poll_thread(cid, thread_ts)

    async def _poll_history(self, cid: str) -> None:
        # After the first look, read everything newer than the last message
        # seen, so a burst between polls (or a 429 back-off) is not dropped.
        cursor = self._history_cursor.get(cid)
        params: dict[str, Any] = {"channel": cid, "limit": 100 if cursor else 6}
        if cursor:
            params["oldest"] = cursor
        hist = await self._poll_get("conversations.history", params)
        raw_msgs = hist.get("messages") if hist else None
        if not isinstance(raw_msgs, list):
            return
        msgs = [m for m in reversed(raw_msgs) if isinstance(m, dict)]
        newest = max((str(m.get("ts", "")) for m in msgs), default="", key=_ts_key)
        if newest and _ts_key(newest) > _ts_key(cursor or "0"):
            self._history_cursor[cid] = newest
        if cid not in self.initialized_channels:
            self.initialized_channels.add(cid)
            # Mark historical messages as seen, except the latest unanswered
            # operator @mention sent within the recent window.
            now_epoch = time.time()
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
            if ts_str and (cid, ts_str) not in self.seen_events:
                await self._handle_slack_event({**m, "channel": cid})

    async def _poll_thread(self, cid: str, thread_ts: str) -> None:
        rep = await self._poll_get(
            "conversations.replies", {"channel": cid, "ts": thread_ts, "limit": 10}
        )
        raw_replies = rep.get("messages") if rep else None
        if not isinstance(raw_replies, list):
            return
        for m in raw_replies:
            if not isinstance(m, dict):
                continue
            ts_str = str(m.get("ts", ""))
            if ts_str and (cid, ts_str) not in self.seen_events:
                await self._handle_slack_event(
                    {**m, "channel": cid, "thread_ts": thread_ts}
                )

    async def _poll_loop(self) -> None:
        # One failed iteration (a Slack outage, a refused command) must not end
        # polling for the rest of the session, so each is logged and retried.
        # While Socket Mode is connected, Slack pushes events, so only the
        # local card sync runs; Slack's history methods are tightly rate limited.
        while not self._closed:
            try:
                await self.sync_approval_cards()
                if not self._socket_connected:
                    await self.poll_channels_once()
            except SlackRateLimited as exc:
                logger.warning("%s", exc)
                await asyncio.sleep(exc.retry_after)
            except Exception:
                logger.exception("Slack poll failed; retrying")
                await asyncio.sleep(POLL_INTERVAL_SECONDS)
            await asyncio.sleep(POLL_INTERVAL_SECONDS)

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
                        self._socket_connected = True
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
                            except Exception:
                                # One bad event must not drop the connection.
                                logger.exception("Slack event handling failed")
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if not self._closed:
                        # The type only: the message can carry the wss:// ticket.
                        logger.warning(
                            "Slack Socket Mode connection failed (%s); reconnecting",
                            type(exc).__name__,
                        )
                        await asyncio.sleep(3.0)
                finally:
                    # Poll again whenever the socket is down, however it ended.
                    self._socket_connected = False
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

    Requires ``SLACK_BRIDGE_BOT_TOKEN`` or ``SLACK_BOT_TOKEN`` (``xoxb-...``),
    and either
    ``SLACK_OPERATOR_USER_ID`` or ``SLACK_USER_TOKEN`` (``xoxp-...``).
    ``SLACK_APP_TOKEN`` (``xapp-...``) enables Socket Mode push when present.
    """
    # A bridge-only Slack app keeps agent programs that use SLACK_BOT_TOKEN
    # through a Slack tools library from posting or editing approval cards.
    bot_token = get_credential("SLACK_BRIDGE_BOT_TOKEN") or get_credential(
        "SLACK_BOT_TOKEN"
    )
    if not bot_token or not bot_token.startswith("xoxb-"):
        return None
    app_token = get_credential("SLACK_BRIDGE_APP_TOKEN") or get_credential(
        "SLACK_APP_TOKEN"
    )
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
