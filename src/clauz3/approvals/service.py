"""FastAPI approval service for clauz3 run."""

import asyncio
import hmac
import json
import math
import secrets
import socket
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from hashlib import sha256
from html import escape
from json import dumps
from pathlib import Path
from typing import TYPE_CHECKING, cast
from urllib.parse import urlparse

import uvicorn
from fastapi import Cookie, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import Scope

from clauz3.approvals.asker import asker_from_dict, describe_asker
from clauz3.approvals.authority import (
    ApprovalAuthorizationError,
    ApprovedLayer,
    authorize_layer,
)
from clauz3.approvals.client import (
    APPROVAL_DECISION_TOKEN_ENV,
    APPROVAL_EXPIRED,
    APPROVAL_SERVICE_ENV,
    APPROVAL_TOKEN_ENV,
    ApprovalServiceError,
    request_id_from_payload,
    sign_approval_receipt,
)
from clauz3.approvals.decisions import (
    REMEMBERABLE_DECISIONS,
    USER_DECISIONS,
    Decision,
    UnknownDecisionError,
    is_approved,
    parse_decision,
)
from clauz3.approvals.descriptions import (
    COVERAGE_LABEL,
    coverage_detail,
    coverage_severity,
    notice_lines,
    render_guarantees,
)
from clauz3.approvals.login_links import (
    APPROVER_SESSION_COOKIE as APPROVER_SESSION_COOKIE,
)
from clauz3.approvals.login_links import (
    check_handoff_fd,
    forget_link,
    hand_off_key,
    http_origin,
    keep_link,
)
from clauz3.approvals.policy import (
    ApprovalPolicy,
    ApprovalPolicyError,
    auto_approval_response,
    check_policy_unchanged,
    evaluate_policy,
)
from clauz3.approvals.profiles.store import ProfileStore
from clauz3.approvals.profiles.verification import verify as verify_profile
from clauz3.approvals.receipts import signing_key
from clauz3.approvals.remote import (
    REMOTE_ORIGIN_SCOPE,
    REMOTE_SCOPE,
    SESSION_PATH,
    RemoteControl,
    RemoteControlError,
    TooManyAttempts,
)
from clauz3.approvals.ui import SCRIPT as UI_SCRIPT
from clauz3.approvals.ui import STYLE as UI_STYLE
from clauz3.approvals.value_warnings import value_warnings
from clauz3.approvals.workspace import WEB as APPROVAL_WEB
from clauz3.approvals.workspace import profile_page as render_profile_page
from clauz3.libraries.mock_metadata import mock_declarations

if TYPE_CHECKING:
    from clauz3.sessions.chat import ChatConfig

#: How long a one-time sign-in ticket stays valid.
LOGIN_TICKET_SECONDS = 60.0

#: Default cap on how long ``POST /requests`` blocks a worker waiting for a
#: human decision before returning 503, so unanswered requests cannot pin the
#: server's small thread pool indefinitely.
DEFAULT_MAX_WAIT_SECONDS = 300.0


def create_approval_app(
    *,
    policy: ApprovalPolicy | None = None,
    authorized_layers: Sequence[ApprovedLayer] = (),
    auth_token: str | None = None,
    decision_token: str | None = None,
    allowed_hosts: Sequence[str] | None = None,
    max_wait_seconds: float | None = DEFAULT_MAX_WAIT_SECONDS,
    profile: ProfileStore | None = None,
    chat_config: "ChatConfig | None" = None,
    remote: RemoteControl | None = None,
) -> FastAPI:
    """Create a simple localhost approval-service app.

    When ``policy`` is given, each incoming request is first evaluated against
    the policy-admin rules. A matching rule resolves the request immediately
    (``auto_approved`` or ``auto_rejected``) without waiting for a human;
    otherwise the request stays pending for a user decision.

    Security controls:

    - ``authorized_layers`` — operator-owned root configurations that policy
      requests may select. With a policy or profile, unconfigured selections
      return 403
      before importing code or reusing a prior approval. The default grants no
      loading authority. A manual-only service does not load requested layers.
    - ``auth_token`` — the *submission* credential held by ``clauz3 run``. When
      set, ``POST /requests`` requires ``Authorization: Bearer <token>``.
    - ``decision_token`` — the *approver* credential. When set, recording a
      decision requires it, either as ``Authorization: Bearer <token>`` or as a
      browser session minted by ``GET /ui/login?key=<token>``, and the HTML UI
      requires that session. The submission token does not authorize
      decisions, so a process that holds only what the runner holds cannot
      approve its own request. No page ever contains either token. When
      ``decision_token`` is omitted, ``auth_token`` doubles as the approver
      credential (the weaker, shared-token configuration); the two must differ
      when both are given.
    - ``allowed_hosts`` — when set, a ``TrustedHostMiddleware`` rejects requests
      whose ``Host`` header is not allow-listed, defeating DNS-rebinding. The
      same set also gates the ``Origin`` header on state-changing POSTs, so a
      cross-origin page cannot drive a decision even within an allow-listed Host.
      (The approver session cookie is ``SameSite=Strict``, so a cross-site page
      cannot send it; the Origin check is defense-in-depth.)
    - ``max_wait_seconds`` — bounds the blocking wait on ``POST /requests`` so an
      unanswered (or flood of) request(s) cannot wedge the worker pool.
    - ``profile`` — operator-owned persistent preferences and history for one
      project. Requires distinct submission/approver credentials and authorized
      layers. Matching independently verifies consent in a bounded subprocess;
      unsupported requests remain manual. Explicit policies and profiles cannot
      yet be composed. Protect the store just like an operator's policy file.
    - ``remote`` — remote control (see :mod:`clauz3.approvals.remote`). Its
      sessions count as approver sessions; requests on its LAN listener pass
      the Host and Origin checks for that LAN address only, and its lifecycle
      endpoints accept only loopback callers.
    """

    # Freeze the operator's registry; later mutations of a caller-owned list
    # must not change this running service's loading authority.
    authorized_layers = tuple(authorized_layers)
    if chat_config is not None and (not auth_token or not decision_token):
        raise ValueError(
            "workspace requires separate submission and approver credentials"
        )
    if profile is not None and policy is not None:
        raise ValueError(
            "remembered profiles and explicit policies cannot yet be combined"
        )
    if profile is not None and (not auth_token or not decision_token):
        raise ValueError(
            "profiles require separate submission and approver credentials"
        )
    if (
        decision_token is not None
        and auth_token is not None
        and _same_secret(decision_token, auth_token)
    ):
        raise ValueError(
            "decision_token must differ from auth_token: the runner's submission "
            "credential must not also authorize decisions"
        )
    approver_token = decision_token if decision_token is not None else auth_token
    approver_sessions: set[str] = set()
    app = FastAPI(title="clauz3 approval service")
    if allowed_hosts is not None:
        app.add_middleware(_LoopbackHosts, allowed_hosts=list(allowed_hosts))
    records: dict[str, dict[str, object]] = {}
    record_layers: dict[str, ApprovedLayer] = {}
    order: list[str] = []
    condition = threading.Condition()

    @app.get("/ui/libraries", response_class=HTMLResponse)
    @app.get("/ui/profile", response_class=HTMLResponse)
    def profile_page(
        request: Request,
        session: str | None = Cookie(default=None, alias=APPROVER_SESSION_COOKIE),
    ) -> HTMLResponse:
        if not _is_approver(None, session, request.scope):
            return _approver_login_required()
        if chat_config is not None:
            from clauz3.sessions.chat import render_workspace

            return HTMLResponse(render_workspace())
        return HTMLResponse(render_profile_page())

    @app.get("/ui/assets/{name}")
    def workspace_asset(name: str) -> Response:
        if name not in {
            "workspace.js",
            "workspaces.js",
            "workspace.css",
            "files.js",
            "libraries.js",
            "markdown.js",
            "tool-cards.js",
            "run-status.js",
            "workspace-edit.js",
            "copy.js",
            "menus.js",
            "history.js",
            "queue.js",
            "signed-out.js",
            "remote.js",
            "remote-login.js",
            "logo.svg",
            "favicon.svg",
        }:
            raise HTTPException(404)
        directory = Path(__file__).parents[1] / "sessions" / "web"
        media_types = {".css": "text/css", ".svg": "image/svg+xml"}
        return Response(
            (directory / name).read_text(),
            media_type=media_types.get(Path(name).suffix, "text/javascript"),
        )

    @app.get("/ui/approval-assets/{name}")
    def approval_asset(name: str) -> Response:
        if name not in {
            "profile.js",
            "profile.css",
            "guarantees.js",
            "approval-wait.js",
        }:
            raise HTTPException(404)
        return Response(
            (APPROVAL_WEB / name).read_text(),
            media_type="text/css" if name.endswith(".css") else "text/javascript",
        )

    @app.get("/api/profile")
    def get_profile(
        request: Request,
        authorization: str | None = Header(default=None),
        session: str | None = Cookie(default=None, alias=APPROVER_SESSION_COOKIE),
    ) -> dict[str, object]:
        _check_approver(authorization, session, request.scope)
        if profile is None:
            raise HTTPException(404, "profiles are not enabled")
        return profile.snapshot()

    @app.post("/api/profile/{action}")
    def change_profile(
        action: str,
        payload: dict[str, object],
        request: Request,
        authorization: str | None = Header(default=None),
        origin: str | None = Header(default=None),
        session: str | None = Cookie(default=None, alias=APPROVER_SESSION_COOKIE),
    ) -> dict[str, object]:
        _check_origin(origin, request)
        _check_approver(authorization, session, request.scope)
        if profile is None:
            raise HTTPException(404, "profiles are not enabled")
        try:
            if action == "remember":
                rule = profile.remember(str(payload.get("id", "")))
                return {"rule_id": rule}
            if action == "disable":
                profile.disable(str(payload.get("id", "")))
                return {"ok": True}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        raise HTTPException(404, "unknown profile action")

    def _check_auth(authorization: str | None) -> None:
        if auth_token is None:
            return
        expected = f"Bearer {auth_token}"
        if authorization is None or not hmac.compare_digest(authorization, expected):
            raise HTTPException(
                status_code=401, detail="missing or invalid bearer token"
            )

    def _is_approver(
        authorization: str | None, session: str | None, scope: Scope
    ) -> bool:
        """Whether a request comes from the approver.

        A remote (phone) session counts only on the LAN listener, from the
        address that redeemed it: on loopback it is no credential at all, so
        a local process holding a phone's cookie gains nothing.
        """
        if approver_token is None:
            return True
        if authorization is not None and _same_secret(
            authorization, f"Bearer {approver_token}"
        ):
            return True
        if session is None:
            return False
        if REMOTE_SCOPE in scope:
            client = scope.get("client")
            return bool(
                remote is not None and client and remote.has_session(session, client[0])
            )
        with condition:
            known_sessions = tuple(approver_sessions)
        return any(_same_secret(session, known) for known in known_sessions)

    def _check_approver(
        authorization: str | None, session: str | None, scope: Scope
    ) -> None:
        if not _is_approver(authorization, session, scope):
            raise HTTPException(
                status_code=401, detail="missing or invalid approver credential"
            )

    def _check_origin(origin: str | None, request: Request) -> None:
        # Non-browser clients (the runner) send no Origin and are unaffected.
        # A same-origin browser POST sends Origin: http://<host>:<port>; reject
        # one whose hostname isn't allow-listed, so a drive-by page on another
        # origin cannot POST a decision even within the same Host. (The Host
        # check defeats DNS-rebinding; this is the complementary CSRF guard.)
        if origin is None:
            return
        if REMOTE_SCOPE in request.scope:
            # A phone's cookie is host-scoped and SameSite ignores ports, so a
            # page from another server on the LAN address would pass a
            # hostname check. Compare the whole origin with the Host the
            # gate pinned.
            if origin != request.scope[REMOTE_ORIGIN_SCOPE]:
                raise HTTPException(status_code=403, detail="origin not allowed")
            return
        if allowed_hosts is None:
            return
        hostname = urlparse(origin).hostname
        if hostname is None or hostname not in set(allowed_hosts):
            raise HTTPException(status_code=403, detail="origin not allowed")

    # The workspace pauses automatic approvals (remembered allow rules and
    # policy allows) for a conversation that gained libraries after it
    # started; automatic rejections still apply.
    approvals_paused = False
    workspace_generation = 0
    # Who asked for the current turn, as the session host attests it with its
    # approver credential (POST /api/asker); stamped on each new request.
    current_asker: dict[str, str] | None = None
    # Bumped by every POST /api/asker. A request snapshots the asker and this
    # generation before verification and fails with 409 if the host changed
    # the asker meanwhile, so work is never attributed to a later turn.
    asker_generation = 0

    def _mark_shown(request_ids: Iterable[str]) -> None:
        """Note the first time an approval page showed each undecided request.

        Called with ``condition`` held, for the cards a page puts on screen,
        so an expired request can say whether anyone could have seen it.
        """
        now = time.time()
        for request_id in request_ids:
            record = records[request_id]
            if "approval" in record or "expired_at" in record:
                continue
            if "first_shown_at" in record:
                continue
            record["first_shown_at"] = now
            if profile is not None and record.get("history_id"):
                profile.shown(str(record["history_id"]), now)

    def _list_requests_internal() -> list[dict[str, object]]:
        with condition:
            return [dict(records[request_id]) for request_id in order]

    def _apply_decision(
        request_id: str,
        decision: Decision,
        *,
        feedback: str | None = None,
        receipt: str | None = None,
        remember: bool = False,
        shown: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        """Record ``decision``; ``shown`` binds it to what the approver saw.

        With ``shown``, the decision applies only while the request is still
        undecided and its fields equal ``shown``, checked under the same lock
        that signs the receipt. ``shown`` must include ``program_sha256``, the
        field the receipt binds, so an empty mapping cannot skip the check.
        """
        if decision not in USER_DECISIONS:
            # Automatic decisions come only from the policy and profiles.
            raise HTTPException(400, "only a person's decision can be recorded")
        if shown is not None and "program_sha256" not in shown:
            raise HTTPException(400, "shown must include program_sha256")
        with condition:
            try:
                record = records[request_id]
            except KeyError as exc:
                raise HTTPException(
                    status_code=404,
                    detail="request not found",
                ) from exc
            if shown is not None:
                if "approval" in record:
                    raise HTTPException(409, "this request has already been decided")
                if any(record.get(key) != value for key, value in shown.items()):
                    raise HTTPException(
                        409,
                        "this request changed after it was shown; "
                        "review it in the web UI",
                    )
            response = _approval_response(
                request_id=request_id,
                decision=decision,
                feedback=feedback,
                receipt=receipt,
                record=record,
            )
            should_remember = remember or (
                profile is not None and decision is Decision.APPROVED_REMEMBER
            )
            if should_remember and (
                profile is None or not record.get("profile_eligible")
            ):
                raise HTTPException(400, "this request cannot be remembered")
            if profile is not None:
                if "approval" in record:
                    raise HTTPException(409, "this request has already been decided")
                if should_remember and decision not in REMEMBERABLE_DECISIONS:
                    raise HTTPException(
                        400, "only approval or rejection can be remembered"
                    )
                profile.decide(
                    str(record["history_id"]), decision, remember=should_remember
                )
            record["approval"] = response
            record["status"] = _status_for_decision(response)
            condition.notify_all()
            return dict(response)

    if chat_config is not None:
        from clauz3.libraries.layout import LayoutError, expand_import_roots
        from clauz3.sessions.chat import install_chat

        workspace_project = Path(chat_config.cwd).resolve()
        initial_project, initial_policy = workspace_project, policy
        profile_path = (
            profile.path
            if profile
            else Path(chat_config.history_file or chat_config.status_file).parent
            / "approval-history.sqlite"
        )

        def activate_workspace(project: Path, reset: bool) -> dict[str, str]:
            nonlocal profile, policy, workspace_project
            nonlocal authorized_layers, auth_token, workspace_generation
            nonlocal current_asker, asker_generation
            next_policy = initial_policy if project == initial_project else None
            next_profile = (
                None if next_policy else ProfileStore(profile_path, project=project)
            )
            with condition:
                if reset:
                    (
                        next_profile or ProfileStore(profile_path, project=project)
                    ).clear()
                workspace_generation += 1
                auth_token = secrets.token_urlsafe(32)
                # A new project starts unattested, like its records and tokens.
                current_asker = None
                asker_generation += 1
                profile, policy = next_profile, next_policy
                workspace_project = project
                authorized_layers = ()
                records.clear()
                record_layers.clear()
                order.clear()
                condition.notify_all()
            return {APPROVAL_TOKEN_ENV: auth_token}

        def activate_workspace_libraries(roots: list[Path], paused: bool) -> None:
            nonlocal authorized_layers, approvals_paused
            # Only the operator-owned workspace manager supplies this selection;
            # incoming approval requests still select, never authorize, roots.
            try:
                import_roots = tuple(expand_import_roots([workspace_project]))
            except LayoutError:
                # An unusable project layout authorizes nothing. Report it for a
                # selection; the empty fallback selection must not raise again.
                with condition:
                    authorized_layers = ()
                    approvals_paused = paused
                if roots:
                    raise
                return
            with condition:
                authorized_layers = (ApprovedLayer(tuple(roots), import_roots),)
                approvals_paused = paused

        install_chat(
            app,
            chat_config,
            lambda session, scope: _is_approver(None, session, scope),
            activate_workspace_libraries,
            activate_workspace,
            allowed_hosts=allowed_hosts,
            remote=remote,
            list_approval_requests=_list_requests_internal,
            decide_approval_request=_apply_decision,
        )

    @app.get("/health")
    def health() -> dict[str, object]:
        return {"ok": True}

    if remote is not None:
        _install_remote_control(app, remote, _check_approver, _check_origin)

    @app.get("/api/auth/verify")
    def verify_approver(
        request: Request,
        authorization: str | None = Header(default=None),
        origin: str | None = Header(default=None),
        session: str | None = Cookie(default=None, alias=APPROVER_SESSION_COOKIE),
    ) -> dict[str, object]:
        if request.headers.get("sec-fetch-site") == "cross-site":
            raise HTTPException(status_code=403, detail="cross-site request")
        _check_origin(origin, request)
        if origin is not None:
            host = request.headers.get("host", "")
            forwarded_proto = (
                request.headers.get("x-forwarded-proto", "")
                .partition(",")[0]
                .strip()
                .lower()
            )
            is_https = request.url.scheme == "https" or forwarded_proto == "https"
            expected = f"{'https' if is_https else 'http'}://{host}"
            if origin != expected:
                raise HTTPException(status_code=403, detail="origin not allowed")
        _check_approver(authorization, session, request.scope)
        return {"ok": True}

    # One-time sign-in tickets: ticket -> monotonic expiry.
    login_tickets: dict[str, float] = {}

    @app.post("/api/login-ticket")
    def login_ticket(
        request: Request, authorization: str | None = Header(default=None)
    ) -> Response:
        """A single-use ticket that signs a browser in, for the next minute.

        The launcher and ``clauz3 login-url`` open ``/ui/login?ticket=…``
        rather than the key link: the opener's command line is visible to
        other processes (``ps``), and a ticket there is worth one sign-in for
        a minute, not the approver key for the server's life. Only a loopback
        caller holding the approver key as a bearer can ask for one.
        """
        # This computer only: loopback, or the address the server is bound to
        # (a server started with --host <address> sees its own callers there).
        client = request.client.host if request.client else None
        server = request.scope.get("server")
        if (
            REMOTE_SCOPE in request.scope
            or client is None
            or not (client in {"127.0.0.1", "::1"} or (server and client == server[0]))
        ):
            raise HTTPException(403, "sign-in tickets are issued on this computer only")
        _check_approver(authorization, None, request.scope)
        ticket = secrets.token_urlsafe(32)
        now = time.monotonic()
        with condition:
            for stale in [t for t, end in login_tickets.items() if end <= now]:
                del login_tickets[stale]
            login_tickets[ticket] = now + LOGIN_TICKET_SECONDS
        return JSONResponse({"ticket": ticket}, headers={"Cache-Control": "no-store"})

    def _redeem_ticket(ticket: str) -> bool:
        with condition:
            for known in list(login_tickets):
                if _same_secret(ticket, known):
                    return login_tickets.pop(known) > time.monotonic()
        return False

    @app.get("/ui/login", response_model=None)
    def login(
        request: Request,
        key: str = "",
        ticket: str = "",
    ) -> RedirectResponse | HTMLResponse:
        # Exchange the approver token (from the operator's terminal) or a
        # one-time ticket for an HttpOnly session cookie, then drop it from
        # the address bar.
        if approver_token is None:
            return RedirectResponse("/ui", status_code=303)
        if ticket:
            if not _redeem_ticket(ticket):
                return _approver_login_required()
        elif not key or not _same_secret(key, approver_token):
            return _approver_login_required()
        session = secrets.token_urlsafe(32)
        with condition:
            approver_sessions.add(session)
        forwarded_proto = (
            request.headers.get("x-forwarded-proto", "")
            .partition(",")[0]
            .strip()
            .lower()
        )
        is_https = request.url.scheme == "https" or forwarded_proto == "https"
        response = RedirectResponse("/ui", status_code=303)
        response.set_cookie(
            APPROVER_SESSION_COOKIE,
            session,
            httponly=True,
            secure=is_https,
            samesite="strict",
            path="/",
        )
        return response

    @app.get("/", response_class=HTMLResponse)
    @app.get("/ui", response_class=HTMLResponse)
    def index(
        request: Request,
        session: str | None = Cookie(default=None, alias=APPROVER_SESSION_COOKIE),
    ) -> HTMLResponse:
        if not _is_approver(None, session, request.scope):
            return _approver_login_required()
        if chat_config is not None:
            from clauz3.sessions.chat import render_workspace

            return HTMLResponse(render_workspace())
        with condition:
            _mark_shown(order)
            return HTMLResponse(_render_index(records=records, order=order))

    @app.post("/api/asker")
    def set_asker(
        payload: dict[str, object],
        request: Request,
        authorization: str | None = Header(default=None),
        origin: str | None = Header(default=None),
        session: str | None = Cookie(default=None, alias=APPROVER_SESSION_COOKIE),
    ) -> dict[str, object]:
        """The session host attests who asked for the work that follows.

        Only the approver credential may set it: the agent holds only the
        submission token, so neither it nor its programs can claim an asker.
        ``{"asker": null}`` clears it.
        """
        nonlocal current_asker, asker_generation
        _check_origin(origin, request)
        if decision_token is None:
            # In the shared-token configuration the agent's submission token
            # is also the approver credential, so it could claim any asker.
            raise HTTPException(
                status_code=403,
                detail="setting the asker requires a distinct decision_token",
            )
        _check_approver(authorization, session, request.scope)
        # The key is required: a missing or misspelled one must not clear
        # attribution silently.
        if set(payload) != {"asker"}:
            raise HTTPException(
                status_code=400, detail='body must be {"asker": <asker or null>}'
            )
        raw = payload["asker"]
        try:
            asker = None if raw is None else asker_from_dict(raw).record()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        with condition:
            # Only a change moves the generation: a host re-asserting the
            # same asker (before each run) must not fail requests in flight.
            if asker != current_asker:
                current_asker = asker
                asker_generation += 1
        return {"asker": asker}

    @app.post("/requests")
    @app.post("/api/requests")
    def create_request(
        payload: dict[str, object],
        request: Request,
        authorization: str | None = Header(default=None),
        origin: str | None = Header(default=None),
    ) -> dict[str, object]:
        _check_origin(origin, request)
        with condition:
            _check_auth(authorization)
            if policy is not None:
                # Never decide against a policy or fact file that changed on
                # disk after it was loaded: refuse until the service restarts.
                try:
                    check_policy_unchanged(policy)
                except ApprovalPolicyError as exc:
                    raise HTTPException(
                        status_code=503, detail=f"approval policy: {exc}"
                    ) from exc
            generation = workspace_generation
            request_asker = current_asker
            request_asker_generation = asker_generation
            request_profile = profile
            request_policy = policy
            request_layers = authorized_layers
        selected_layer: ApprovedLayer | None = None
        if request_policy is not None or request_profile is not None:
            try:
                selected_layer = authorize_layer(
                    payload, authorized_layers=request_layers
                )
            except ApprovalAuthorizationError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
        request_id = request_id_from_payload(payload)
        # Only operator-authorized paths may supply UI metadata. A manual-only
        # service must not read arbitrary paths from a submitted request.
        metadata_layer = selected_layer
        if metadata_layer is None and request_layers:
            with suppress(ApprovalAuthorizationError):
                metadata_layer = authorize_layer(
                    payload, authorized_layers=request_layers
                )
        declarations = None
        if metadata_layer is not None and metadata_layer.trusted_roots:
            roots = list(metadata_layer.trusted_roots)
            # Prefer project-relative labels; unrelated/cross-drive roots retain
            # absolute labels without requiring a common filesystem ancestor.
            project = next(
                (
                    base
                    for base in metadata_layer.import_roots
                    if all(root.is_relative_to(base) for root in roots)
                ),
                None,
            )
            declarations = mock_declarations(project, roots)
        basis = None
        presentation = None
        profile_error = None
        if metadata_layer is not None:
            # Do not hold the UI/decision lock during proof. The worker has a
            # wall-clock deadline and no signing key or approver credential.
            try:
                presentation = verify_profile(
                    payload,
                    metadata_layer,
                    project=request_profile.project
                    if request_profile
                    else str((metadata_layer.import_roots or (Path.cwd(),))[-1]),
                )
                if presentation.get("profile_eligible", True):
                    basis = presentation
                else:
                    profile_error = (
                        "This verified contract requires approval each time; "
                        "remembering its arguments is not supported."
                    )

            except Exception:
                profile_error = (
                    "Independent verification unavailable; "
                    "this request cannot be remembered."
                )
        with condition:
            if generation != workspace_generation:
                raise HTTPException(409, "Workspace changed during verification")
            if request_asker_generation != asker_generation:
                raise HTTPException(409, "Asker changed during verification")
            previous = records.get(request_id)
            other_asker = (
                previous is not None and previous.get("asker") != request_asker
            )
            if other_asker and previous is not None and not previous.get("approval"):
                # A pending request belongs to the turn that asked for it: it
                # never moves to a later asker or re-runs policy as them.
                raise HTTPException(409, "request ID already belongs to another asker")
            if profile is not None and previous is not None:
                fields = (
                    "program",
                    "target",
                    "program_sha256",
                    "guarantees",
                    "coverage",
                    "trusted_roots",
                    "import_roots",
                )
                if any(previous.get(k) != payload.get(k) for k in fields):
                    raise HTTPException(
                        409, "request ID already belongs to another submission"
                    )
                if previous.get("approval"):
                    # Each resubmission is a new execution: reconsult current
                    # rules and mint a new receipt, never reuse a past decision.
                    previous = None
                elif previous.get("profile_signature") != (
                    basis.get("signature") if basis is not None else None
                ):
                    raise HTTPException(
                        409, "verification context changed for a pending request"
                    )
            if other_asker:
                # Request IDs are program hashes, so another asker running the
                # same program reuses a decided request's ID. That is their own
                # new submission: nothing of the earlier decision carries over,
                # and policy and remembered rules are consulted as them.
                previous = None
            previous_approval = (
                previous.get("approval") if previous is not None else None
            )
            is_new = request_id not in records
            record = {
                **payload,
                "request_id": request_id,
                "status": "pending",
            }
            # Decision state belongs to the service, never to the submitter,
            # and so does the asker: only the host attests it.
            record.pop("approval", None)
            record.pop("auto_decision", None)
            record.pop("asker", None)
            # So is the timing of the wait and of what the approver saw. A
            # second waiter for a request still waiting shares its card, so
            # when it was first shown carries over; after an expiry the new
            # wait must be shown afresh.
            for field in _WAIT_FIELDS:
                record.pop(field, None)
            if (
                previous is not None
                and "approval" not in previous
                and "expired_at" not in previous
                and "first_shown_at" in previous
            ):
                record["first_shown_at"] = previous["first_shown_at"]
            if request_asker is not None:
                record["asker"] = dict(request_asker)
            record.pop("library_mock_declarations", None)
            if declarations is not None:
                record["library_mock_declarations"] = declarations
            record.pop("contract_documentation", None)
            record.pop("contract_descriptions", None)
            record.pop("contract_identities", None)
            record.pop("contract_scopes", None)
            record.pop("domain_notices", None)
            record.pop("domain_notices_unverified", None)
            record.pop("domain_notices_submitted", None)
            if not request_layers:
                # Manual-only service: nothing is verified, as for coverage.
                record["domain_notices"] = domain_notices(payload.get("coverage"))
                record["domain_notices_submitted"] = True
            elif presentation is not None:
                # Only from the independently verified coverage: a notice the
                # verifier did not re-derive is never shown as a fixed line.
                record["domain_notices"] = domain_notices(presentation.get("coverage"))
            else:
                # Verification failed, timed out or the layer is not one of
                # the authorized ones. The submitted coverage proves nothing:
                # it may carry a forged notice or omit a real one. Show
                # neither, and say the card's notes could not be verified.
                record["domain_notices"] = []
                record["domain_notices_unverified"] = True
            # Computed from the request's own text, so it needs no verified layer
            # and a submitter can neither forge nor omit a warning.
            record["value_warnings"] = value_warnings(
                [str(item) for item in _list(payload.get("guarantees"))]
            )
            if presentation is not None:
                for field in (
                    "contract_documentation",
                    "contract_descriptions",
                    "contract_identities",
                    "contract_scopes",
                ):
                    record[field] = presentation.get(field, {})
            for field in (
                "profile_eligible",
                "profile_error",
                "approvals_paused",
                "profile_signature",
                "history_id",
            ):
                record.pop(field, None)
            if profile is not None:
                record["profile_eligible"] = basis is not None
                record["profile_signature"] = basis["signature"] if basis else None
                if profile_error:
                    record["profile_error"] = profile_error
                record["history_id"] = (
                    previous["history_id"]
                    if previous is not None
                    else profile.record(record, basis)
                )
            same_layer = (
                selected_layer is None
                or record_layers.get(request_id) == selected_layer
            )
            if isinstance(previous_approval, dict) and same_layer:
                record["approval"] = previous_approval
                record["status"] = _status_for_decision(previous_approval)
            elif policy is not None:
                assert selected_layer is not None
                # Freeze the authorized selection even if a request-controlled
                # path alias changes before evaluation. Keep the original
                # record for display and receipt signing.
                policy_request = {
                    **record,
                    "trusted_roots": [
                        str(path) for path in selected_layer.trusted_roots
                    ],
                    "import_roots": [str(path) for path in selected_layer.import_roots],
                }
                try:
                    decision = evaluate_policy(
                        policy, policy_request, authorized_layers=(selected_layer,)
                    )
                except ApprovalAuthorizationError as exc:
                    raise HTTPException(status_code=403, detail=str(exc)) from exc
                if (
                    decision is not None
                    and decision.decision is Decision.AUTO_APPROVED
                    and approvals_paused
                ):
                    record["approvals_paused"] = True
                    decision = None
                if decision is not None:
                    auto_approval = auto_approval_response(
                        request_id=request_id,
                        decision=decision,
                    )
                    # Replace the placeholder receipt with a signed one so an
                    # auto-approved request survives the runner's verification.
                    key = signing_key()
                    if key is not None and "receipt" in auto_approval:
                        auto_approval["receipt"] = sign_approval_receipt(
                            signing_key_b64=key,
                            request_id=request_id,
                            request_payload=record,
                            decision=decision.decision,
                            asker=request_asker,
                        )
                    record["approval"] = auto_approval
                    record["status"] = _status_for_decision(auto_approval)
                    record["auto_decision"] = {
                        "rule": decision.rule,
                        "reason": decision.reason,
                        # The files the policy was grounded against.
                        "policy_sources": [
                            {"path": str(path), "sha256": digest}
                            for path, digest in policy.sources
                        ],
                    }
            if profile is not None and basis is not None and "approval" not in record:
                rule = profile.match(str(basis["signature"]))
                if (
                    rule is not None
                    and rule["decision"] == "allow"
                    and approvals_paused
                ):
                    record["approvals_paused"] = True
                    rule = None
                if rule is not None:
                    action = (
                        Decision.AUTO_APPROVED
                        if rule["decision"] == "allow"
                        else Decision.AUTO_REJECTED
                    )
                    response = _approval_response(
                        request_id=request_id,
                        decision=action,
                        feedback=None,
                        receipt=None,
                        record=record,
                    )
                    profile.decide(str(record["history_id"]), action, str(rule["id"]))
                    record["approval"] = response
                    record["status"] = _status_for_decision(response)
                    record["auto_decision"] = {
                        "rule": rule["id"],
                        "reason": "Remembered exact contract in this project",
                    }
            if profile is not None and previous is not None:
                previous.clear()
                previous.update(record)
                record = previous
            records[request_id] = record
            if selected_layer is not None:
                record_layers[request_id] = selected_layer
            if is_new:
                order.append(request_id)
            condition.notify_all()

            deadline = (
                None
                if max_wait_seconds is None
                else time.monotonic() + max_wait_seconds
            )
            # This wait's own wall-clock expiry, for the card's countdown. A
            # later submission of the same request extends it; only the
            # waiter whose expiry is still the record's marks it expired.
            expires_at: float | None = None
            if max_wait_seconds is not None and "approval" not in records[request_id]:
                waiting = records[request_id]
                expires_at = time.time() + max_wait_seconds
                waiting["expires_at"] = expires_at
                if profile is not None and waiting.get("history_id"):
                    # A resubmission reuses the history row: it is waiting
                    # again, and was shown only if its card carried over.
                    shown_at = waiting.get("first_shown_at")
                    profile.rewait(
                        str(waiting["history_id"]),
                        float(shown_at) if isinstance(shown_at, (int, float)) else None,
                    )
            while True:
                if generation != workspace_generation:
                    raise HTTPException(409, "Workspace changed; request cancelled")
                if (
                    selected_layer is not None
                    and record_layers.get(request_id) != selected_layer
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="request superseded by a different authorized layer",
                    )
                if records[request_id].get("asker") != request_asker:
                    # Another asker's fresh submission of the same program
                    # replaced this one: its decision is not this request's.
                    raise HTTPException(
                        status_code=409, detail="request superseded by another asker"
                    )
                approval = (record if profile is not None else records[request_id]).get(
                    "approval"
                )
                if isinstance(approval, dict):
                    return dict(cast(dict[str, object], approval))
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    expired, now = records[request_id], time.time()
                    if expired.get("expires_at") == expires_at:
                        expired["expired_at"] = now
                        if profile is not None and expired.get("history_id"):
                            profile.expired(str(expired["history_id"]), now)
                    raise HTTPException(
                        status_code=503,
                        detail={
                            "error": APPROVAL_EXPIRED,
                            "message": "approval timed out awaiting a human decision",
                            "waited_seconds": max_wait_seconds,
                            # None when no approval page ever showed the card.
                            "shown_at": expired.get("first_shown_at"),
                        },
                    )
                condition.wait(timeout=remaining)

    @app.get("/requests")
    @app.get("/api/requests")
    def list_requests() -> list[dict[str, object]]:
        return _list_requests_internal()

    @app.get("/requests/{request_id}")
    @app.get("/api/requests/{request_id}")
    def get_request(request_id: str) -> dict[str, object]:
        with condition:
            try:
                return dict(records[request_id])
            except KeyError as exc:
                raise HTTPException(
                    status_code=404,
                    detail="request not found",
                ) from exc

    @app.post("/requests/{request_id}/decision")
    @app.post("/api/requests/{request_id}/decision")
    def decide_request(
        request_id: str,
        payload: dict[str, object],
        request: Request,
        authorization: str | None = Header(default=None),
        origin: str | None = Header(default=None),
        session: str | None = Cookie(default=None, alias=APPROVER_SESSION_COOKIE),
    ) -> dict[str, object]:
        _check_origin(origin, request)
        _check_approver(authorization, session, request.scope)
        # Issue #62: an unknown string is a protocol error, not a denial. Refuse
        # it before touching the record or the profile, so nothing is stored
        # and the runner keeps waiting for a real decision.
        try:
            decision = parse_decision(payload.get("decision"), allowed=USER_DECISIONS)
        except UnknownDecisionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        feedback = _optional_text(payload.get("feedback"))
        receipt = _optional_text(payload.get("receipt"))
        return _apply_decision(
            request_id,
            decision,
            feedback=feedback,
            receipt=receipt,
            remember=payload.get("remember") is True,
        )

    @app.get("/ui/rows", response_class=HTMLResponse)
    def index_rows(
        request: Request,
        session: str | None = Cookie(default=None, alias=APPROVER_SESSION_COOKIE),
        shown: str = "",
    ) -> HTMLResponse:
        """Every card; ``shown`` lists the requests the polling page displays.

        Pages poll for all cards but display only some (a request's own page,
        the workspace's current conversation, the list's selected tab), so
        each says which cards it has on screen rather than counting as having
        shown them all.
        """
        if not _is_approver(None, session, request.scope):
            return _approver_login_required()
        with condition:
            _mark_shown(
                request_id for request_id in shown.split(",") if request_id in records
            )
            return HTMLResponse(_render_rows(records=records, order=order))

    @app.get("/ui/requests/{request_id}", response_class=HTMLResponse)
    def request_detail(
        request_id: str,
        request: Request,
        session: str | None = Cookie(default=None, alias=APPROVER_SESSION_COOKIE),
    ) -> HTMLResponse:
        if not _is_approver(None, session, request.scope):
            return _approver_login_required()
        with condition:
            if request_id not in records:
                raise HTTPException(status_code=404, detail="request not found")
            _mark_shown([request_id])
            record = dict(records[request_id])
        return HTMLResponse(_render_request(record))

    return app


class _LoopbackHosts(TrustedHostMiddleware):
    """The Host allow-list, except for requests the remote gate let through.

    :class:`~clauz3.approvals.remote.RemoteGate` already requires their Host
    to be exactly the LAN address it listens on.
    """

    async def __call__(self, scope, receive, send):  # type: ignore[no-untyped-def]
        if REMOTE_SCOPE in scope:
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


def _install_remote_control(
    app: FastAPI,
    remote: RemoteControl,
    check_approver: Callable[[str | None, str | None, Scope], None],
    check_origin: Callable[[str | None, Request], None],
) -> None:
    """The Remote control sheet's API and the phone's credential exchange."""

    def loopback(request: Request) -> bool:
        return REMOTE_SCOPE not in request.scope and bool(
            request.client and request.client.host in {"127.0.0.1", "::1"}
        )

    @app.get("/api/remote")
    def remote_status(
        request: Request,
        details: bool = False,
        authorization: str | None = Header(default=None),
        session: str | None = Cookie(default=None, alias=APPROVER_SESSION_COOKIE),
    ) -> Response:
        check_approver(authorization, session, request.scope)
        # The share URL (the credential) only for the open sheet, not for
        # every workspace tab's status badge.
        return JSONResponse(
            remote.snapshot(manage=loopback(request), reveal=details),
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/remote/{action}")
    async def remote_lifecycle(
        action: str,
        request: Request,
        via: str = "lan",
        authorization: str | None = Header(default=None),
        origin: str | None = Header(default=None),
        session: str | None = Cookie(default=None, alias=APPROVER_SESSION_COOKIE),
    ) -> Response:
        # Starting, stopping and rotating stay with the computer's own user:
        # a phone holding the remote credential cannot manage the listener.
        if not loopback(request):
            raise HTTPException(403, "remote control is managed from this computer")
        check_origin(origin, request)
        # The full origin, port included: SameSite ignores ports, so another
        # local web server's page could otherwise post with the cookie.
        proto = request.headers.get("x-forwarded-proto", "http").partition(",")[0]
        expected = f"{proto.strip().lower()}://{request.headers.get('host')}"
        if origin is not None and origin != expected:
            raise HTTPException(403, "origin not allowed")
        check_approver(authorization, session, request.scope)
        if action not in {"start", "stop"}:
            raise HTTPException(404, "unknown remote-control action")
        try:
            await (remote.start(via) if action == "start" else remote.stop())
        except RemoteControlError as exc:
            raise HTTPException(409, str(exc)) from exc
        # The snapshot reads `tailscale status` when stopped: off the loop.
        snapshot = await asyncio.to_thread(remote.snapshot, manage=True)
        return JSONResponse(snapshot, headers={"Cache-Control": "no-store"})

    @app.post(SESSION_PATH)
    async def remote_session(request: Request) -> Response:
        lan = request.scope.get(REMOTE_SCOPE)
        if lan is None:
            raise HTTPException(404)
        origin = request.scope[REMOTE_ORIGIN_SCOPE]
        if request.headers.get("origin") != origin:
            raise HTTPException(403, "origin not allowed")
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > 4096:  # a key is 43 characters
                raise HTTPException(413, "request too large")
        try:
            payload = json.loads(body)
        except ValueError:
            raise HTTPException(400, "expected a JSON body") from None
        key = payload.get("key") if isinstance(payload, dict) else None
        if not isinstance(key, str) or not key:
            raise HTTPException(400, "missing key")
        client = request.client.host if request.client else "unknown"
        try:
            token = remote.redeem(key, client)
        except TooManyAttempts:
            raise HTTPException(
                429, "too many failed sign-in attempts; wait a minute"
            ) from None
        if token is None:
            raise HTTPException(401, "this remote-control link is no longer valid")
        response = JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})
        response.set_cookie(
            APPROVER_SESSION_COOKIE,
            token,
            httponly=True,
            samesite="strict",
            secure=origin.startswith("https://"),
            path="/",
        )
        return response


def _same_secret(given: str, expected: str) -> bool:
    # Compare as bytes: ``hmac.compare_digest`` raises on non-ASCII ``str``,
    # which would turn a crafted header, cookie, or key into a 500.
    return hmac.compare_digest(
        given.encode("utf-8", "surrogatepass"), expected.encode()
    )


def _approver_login_required() -> HTMLResponse:
    return HTMLResponse(
        _page(
            "sign-in required",
            """
            <p>This tab is not signed in. This usually happens after the
            clauz3 server restarts, which changes its private sign-in
            link.</p>
            <p>Run <code>clauz3 login-url</code> in a terminal on this computer
            to sign in again in your browser.</p>
            <p id="remote-sign-in">On a phone or tablet? Scan the QR code in
            the workspace's <strong>Remote control</strong> sheet on the
            computer again. Each start of remote control makes a new one.</p>
            <script src="/ui/assets/remote-login.js"></script>
            """,
        ),
        status_code=401,
    )


def _approval_response(
    *,
    request_id: str,
    decision: Decision,
    feedback: str | None,
    receipt: str | None,
    record: Mapping[str, object],
) -> dict[str, object]:
    response: dict[str, object] = {
        "decision": decision.value,
        "request_id": request_id,
    }
    if feedback:
        response["feedback"] = feedback
    if decision.approved:
        response["receipt"] = _decision_receipt(request_id, decision, receipt, record)
    return response


def _decision_receipt(
    request_id: str,
    decision: Decision,
    explicit: str | None,
    record: Mapping[str, object],
) -> str:
    """Sign an Ed25519 receipt from the stored record, or fall back legacy.

    A signed receipt binds the run the approver actually saw (program +
    guarantees + coverage); the runner refuses anything it can't verify, so the
    legacy ``local-<id>`` form is only useful in keyless demos.
    """

    if explicit is not None:
        return explicit
    key = signing_key()
    if key is None:
        return f"local-{request_id}"
    # The stored record's asker was set by the service (create_request drops
    # any submitted one), so it is the attested asker.
    asker = record.get("asker")
    return sign_approval_receipt(
        signing_key_b64=key,
        request_id=request_id,
        request_payload=record,
        decision=decision,
        asker=asker if isinstance(asker, Mapping) else None,
    )


def _optional_text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _status_for_decision(approval: Mapping[str, object]) -> str:
    if is_approved(approval.get("decision")):
        return "approved"
    return "denied"


def _render_rows(*, records: Mapping[str, dict[str, object]], order: list[str]) -> str:
    return "\n".join(_render_card(records[key]) for key in reversed(order)) or (
        "<p class='empty'>No approval requests yet.</p>"
    )


def _render_index(*, records: Mapping[str, dict[str, object]], order: list[str]) -> str:
    cards = _render_rows(records=records, order=order) if order else ""
    return _page(
        "clauz3 approvals",
        f"""
        <p><a href="/ui/profile">Profile and history</a></p>
        <nav class="tabs" role="tablist" aria-label="Approval status">
          <button role="tab" id="tab-pending" data-filter="pending" aria-selected="true"
                  aria-controls="requests-body">Awaiting approval
                  <span class="count">0</span></button>
          <button role="tab" id="tab-approved" data-filter="approved"
                  aria-selected="false"
                  aria-controls="requests-body" tabindex="-1">Approved
                  <span class="count">0</span></button>
          <button role="tab" id="tab-denied" data-filter="denied" aria-selected="false"
                  aria-controls="requests-body" tabindex="-1">Rejected
                  <span class="count">0</span></button>
        </nav>
        <p id="connection-status" role="status"></p>
        <p id="announcement" class="sr-only" role="status"></p>
        <div id="requests-body">{cards}</div>
        <p id="empty-state" class="empty">No approval requests yet.</p>
        {UI_SCRIPT}
        """,
    )


def _render_card(record: Mapping[str, object], *, single: bool = False) -> str:
    request_id = str(record.get("request_id", "unknown"))
    approval = _mapping(record.get("approval"))
    status = _status_for_decision(approval) if approval else "pending"
    label = escape(_decision_label(approval))
    guarantees = render_guarantees(record)
    proofs = (
        "\n".join(
            f"<li>{escape(_summary(item))}</li>" for item in _list(record.get("proofs"))
        )
        or "<li>None recorded.</li>"
    )
    version = sha256(dumps(dict(record), sort_keys=True).encode()).hexdigest()
    policy_note = (
        "<p>No domain policies applied.</p>"
        if not _list(record.get("coverage"))
        else ""
    )
    hidden = " hidden" if not single and status != "pending" else ""
    return f"""
    <article class="request-card" data-request-id="{escape(request_id)}"
             data-status="{status}" data-version="{version}"{hidden}>
      <div class="card-heading">
        <h2>{escape(str(record.get("target", "main")))}</h2>
        <span class="status-badge">{label}</span>
      </div>
      <a class="request-link" href="/ui/requests/{escape(request_id)}">
        {escape(request_id)}</a>
      {_render_asker(record.get("asker"))}
      <h3>Verified limits</h3><ul class="contract-list">{guarantees}</ul>
      {_render_notices(record)}
      {_render_mock_declarations(record.get("library_mock_declarations"))}
      {_render_coverage(record.get("coverage"))}
      {_render_auto_decision(record.get("auto_decision"))}
      {_render_wait(record, approval)}
      {_render_approval_block(approval=approval)}
      {_render_paused(record, approval)}{_render_remember(record, approval)}
      <details data-panel="source"><summary>Program source</summary>
        <pre>{escape(str(record.get("program", "")))}</pre></details>
      <details data-panel="proofs"><summary>Proof results</summary>
        <ul>{proofs}</ul></details>
      <details data-panel="record"><summary>Technical request details</summary>
        {policy_note}
        <pre>{escape(dumps(dict(record), indent=2, sort_keys=True))}</pre></details>
    </article>
    """


def _render_asker(value: object) -> str:
    """The host-attested asker, when the host set one."""
    if not isinstance(value, Mapping):
        return ""
    return f'<p class="asker">Asked by {escape(describe_asker(value))}</p>'


def _render_mock_declarations(value: object) -> str:
    metadata = _mapping(value)
    effects = _list(metadata.get("declared_mock"))
    errors = _list(metadata.get("errors"))
    if not effects and not errors:
        return ""
    label = "Includes simulated tools" if effects else "Source inspection details"
    names = "".join(f"<li><code>{escape(str(item))}</code></li>" for item in effects)
    problems = "".join(f"<li>{escape(str(item))}</li>" for item in errors)
    return (
        '<aside class="mock-declarations"><details data-panel="mock-effects">'
        f"<summary>{label}</summary>"
        + (
            "<p>The library author marks these tools as simulations. "
            "This is not enforced isolation; review the implementation for details.</p>"
            f"<ul>{names}</ul>"
            if effects
            else ""
        )
        + (
            f"<p>Could not inspect all sources:</p><ul>{problems}</ul>"
            if problems
            else ""
        )
        + "</details></aside>"
    )


def _render_paused(record: Mapping[str, object], approval: Mapping[str, object]) -> str:
    if not record.get("approvals_paused") or approval:
        return ""
    return (
        "<p>An automatic approval rule matches, but automatic approvals are "
        "paused in this conversation because libraries were added after it "
        "started.</p>"
    )


def _render_remember(
    record: Mapping[str, object], approval: Mapping[str, object]
) -> str:
    if record.get("profile_error"):
        return f"<p>{escape(str(record['profile_error']))}</p>"
    if not record.get("profile_eligible"):
        return ""
    if approval:
        return (
            '<p><a href="/ui/profile">'
            "Manage this decision in profile and history</a></p>"
        )
    return """<p>Remember this exact contract for this project and trusted code:</p>
    <button data-decision="approved_once" data-remember="true">
      Approve and remember</button>
    <button data-decision="rejected" data-remember="true">
      Reject and remember</button>"""


def _render_request(record: Mapping[str, object]) -> str:
    request_id = str(record.get("request_id", "unknown"))
    return _page(
        "clauz3 approvals",
        f'<p><a href="/ui">Back to requests</a></p>'
        '<p id="connection-status" role="status"></p>'
        '<p id="announcement" class="sr-only" role="status"></p>'
        f'<div id="requests-body" data-single="{escape(request_id)}">'
        + _render_card(record, single=True)
        + "</div>"
        + UI_SCRIPT,
    )


def _render_auto_decision(value: object) -> str:
    auto = _mapping(value)
    if not auto:
        return ""
    rule = str(auto.get("rule", ""))
    reason = str(auto.get("reason") or "")
    detail = f" — {escape(reason)}" if reason else ""
    return (
        "<p class='auto'>Decided automatically by policy rule "
        f"<code>{escape(rule)}</code>{detail}</p>"
    )


#: Service-owned timing of a request's wait; never taken from a submission.
_WAIT_FIELDS = ("expires_at", "expired_at", "first_shown_at")


def _time_left(seconds: float) -> str:
    """Remaining wait as the card shows it (the page script keeps it current).

    >>> _time_left(299.2), _time_left(61), _time_left(59.5), _time_left(0.4)
    ('5 min', '2 min', '60 s', '1 s')
    """
    if seconds > 60:
        return f"{math.ceil(seconds / 60)} min"
    return f"{max(1, math.ceil(seconds))} s"


def _render_wait(record: Mapping[str, object], approval: Mapping[str, object]) -> str:
    """How long an undecided request still waits, or that its wait ran out."""
    if approval:
        return ""
    if record.get("expired_at") is not None:
        return (
            '<p class="request-wait expired">Nobody decided in time; this '
            "request has expired and nothing ran.</p>"
        )
    expires_at = record.get("expires_at")
    if not isinstance(expires_at, (int, float)):
        return ""
    left = expires_at - time.time()
    if left <= 0:
        return '<p class="request-wait expired">Approval time has run out.</p>'
    return (
        f'<p class="request-wait" data-expires-at="{expires_at:.3f}">'
        f"Waiting for a decision: {_time_left(left)} left</p>"
    )


def _render_approval_block(
    *,
    approval: Mapping[str, object],
) -> str:
    if approval:
        feedback = str(approval.get("feedback") or "")
        note = f'<p class="decision-note">{escape(feedback)}</p>' if feedback else ""
        receipt = approval.get("receipt")
        receipt_panel = (
            '<details data-panel="receipt"><summary>Approval receipt</summary>'
            f"<pre>{escape(str(receipt))}</pre></details>"
            if receipt
            else ""
        )
        return (
            '<div class="decision-summary">'
            f"<p><strong>{escape(_decision_label(approval))}</strong></p>"
            f"{note}"
            f"{receipt_panel}</div>"
        )

    return """
    <label>Optional reason or note
      <textarea spellcheck="true"></textarea>
    </label>
    <div class="actions">
      <button type="button" class="approve" data-decision="approved_once">
        Approve</button>
      <button type="button" data-decision="rejected_contract">Reject contract</button>
      <button type="button" data-decision="request_more">Need more info</button>
      <button type="button" data-decision="rejected">Reject</button>
    </div>
    <p class="decision-result" role="status"></p>
    """


def _page(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{escape(title)}</title>
  <style>
    {UI_STYLE}
    body {{
      color: #202124;
      font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      line-height: 1.5;
      margin: 2rem auto;
      max-width: 960px;
      padding: 0 1rem;
    }}
    header {{
      border-bottom: 1px solid #d5d7db;
      margin-bottom: 1.5rem;
    }}
    textarea, pre {{
      background: #f7f8fa;
      border: 1px solid #d5d7db;
      border-radius: 4px;
      box-sizing: border-box;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      overflow: auto;
      padding: 0.75rem;
      width: 100%;
    }}
    textarea {{
      min-height: 6rem;
    }}
    button {{
      margin: 0.5rem 0.4rem 0 0;
      padding: 0.4rem 0.7rem;
    }}
    details summary {{
      cursor: pointer;
    }}
    label {{
      display: block;
      font-weight: 600;
      margin-bottom: 0.35rem;
    }}
    .approve {{
      font-weight: 700;
    }}
    .empty {{
      color: #6b7280;
    }}
    ul.coverage {{
      list-style: none;
      padding-left: 0;
    }}
    .domain-notices {{
      background: #fdf7e6;
      border-left: 4px solid #b58105;
      border-radius: 3px;
      font-weight: 600;
      margin: 0.5rem 0;
      padding: 0.35rem 0.6rem;
    }}
    .domain-notices h3 {{
      font-size: 0.85rem;
      margin: 0 0 0.2rem;
    }}
    .domain-notices p {{
      margin: 0.2rem 0;
    }}
    .cov {{
      border-left: 4px solid #d5d7db;
      border-radius: 3px;
      margin: 0.3rem 0;
      padding: 0.35rem 0.6rem;
    }}
    .cov-covered {{
      background: #f2fbf4;
      border-left-color: #1a7f37;
    }}
    .cov-recommended_gap {{
      background: #fdf7e6;
      border-left-color: #bf8700;
    }}
    .cov-silent_gap, .cov-required_gap {{
      background: #fdeff0;
      border-left-color: #cf222e;
    }}
  </style>
</head>
<body>
  <header>
    <h1>{escape(title)}</h1>
    <p>Review what the agent wants to do, then approve or reject.</p>
  </header>
  {body}
  <script src="/ui/approval-assets/approval-wait.js" defer></script>
</body>
</html>
"""


# Severity rank: gaps sort above covered; silent/required are loudest.
def _render_coverage(value: object) -> str:
    entries = [_mapping(item) for item in _list(value)]
    if not entries:
        return ""
    entries.sort(key=coverage_severity, reverse=True)
    items = []
    for entry in entries:
        status = str(entry.get("status", "covered"))
        domain = str(entry.get("domain", "?"))
        label = COVERAGE_LABEL.get(status, status)
        items.append(
            f"<li class='cov cov-{escape(status)}'>"
            f"<strong>{escape(domain)}</strong> — {escape(label)}"
            f"{escape(coverage_detail(entry))}</li>"
        )
    return f"<ul class='coverage'>{''.join(items)}</ul>"


def domain_notices(coverage: object) -> list[str]:
    """The distinct, non-empty string notices in a coverage report, sorted."""
    notices = (entry.get("notice") for entry in map(_mapping, _list(coverage)))
    return sorted({notice for notice in notices if isinstance(notice, str) and notice})


#: Shown in place of the libraries' fixed notes when they could not be verified.
def _render_notices(record: Mapping[str, object]) -> str:
    """The fixed lines of the domains a program uses, such as a hand-off's.

    See :func:`clauz3.approvals.descriptions.notice_lines`, which chat
    bridges use too, so every approver sees the same disclosure.
    """
    shown = notice_lines(record)
    if shown is None:
        return ""
    heading, notices = shown
    lines = "".join(f"<p>{escape(notice)}</p>" for notice in notices)
    return (
        f"<aside class='domain-notices' role='note'><h3>{heading}</h3>{lines}</aside>"
    )


def _mapping(value: object) -> Mapping[str, object]:
    if isinstance(value, dict):
        return value
    return {}


def _list(value: object) -> list[object]:
    if isinstance(value, list):
        return value
    return []


def _decision_label(approval: Mapping[str, object]) -> str:
    if not approval:
        return "Awaiting approval"
    decision = str(approval.get("decision", "unknown"))
    return {
        "approved_once": "Approved once",
        "approved_remember": "Approved and remembered",
        "auto_approved": "Approved automatically",
        "auto_rejected": "Rejected automatically",
        "rejected_contract": "Contract rejected",
        "request_more": "More information requested",
        "rejected": "Rejected",
    }.get(decision, f"Decision: {decision}")


def _summary(value: object) -> str:
    if isinstance(value, dict):
        name = value.get("name", "unknown")
        conclusion = value.get("conclusion", "unknown")
        description = value.get("description", "")
        return f"{name}: {conclusion} {description}".strip()
    return str(value)


def serve_approval_service(
    *,
    host: str,
    port: int,
    policy: ApprovalPolicy | None = None,
    authorized_layers: Sequence[ApprovedLayer] = (),
    auth_token: str | None = None,
    decision_token: str | None = None,
    approver_key_fd: int | None = None,
    approver_token_generated: bool = False,
) -> None:
    """Start a blocking localhost FastAPI approval service.

    Authenticates submissions with ``auth_token`` (the runner's credential) and
    decisions with ``decision_token`` (the approver's credential), and rejects
    requests whose ``Host`` header is not the bound host or a localhost alias,
    to defeat DNS-rebinding. The approver key is never printed: it is saved
    privately for ``clauz3 login-url``, or, with ``approver_key_fd``, written
    to a descriptor inherited from a trusted parent process instead. When
    ``approver_token_generated`` and neither works, nobody could ever learn
    the token, so the service refuses to start.
    """
    approver_token = decision_token if decision_token is not None else auth_token
    if approver_key_fd is not None:
        if not approver_token:
            # The host would wait forever for a key that does not exist.
            raise ValueError(
                "--approver-key-fd needs auth; it has no key with --no-auth"
            )
        check_handoff_fd(approver_key_fd)

    allowed_hosts = sorted({host, "127.0.0.1", "localhost", "::1"})
    app = create_approval_app(
        policy=policy,
        authorized_layers=authorized_layers,
        auth_token=auth_token,
        decision_token=decision_token,
        allowed_hosts=allowed_hosts,
    )
    # Bind before printing or saving anything: a second service on a busy port
    # must fail here, without replacing the running server's saved link.
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.create_server((host, port), family=family) as listener:
        origin = http_origin(host, listener.getsockname()[1])
        print(f"{APPROVAL_SERVICE_ENV}={origin}", flush=True)
        if auth_token:
            print(f"CLAUZ3_APPROVAL_TOKEN={auth_token}", flush=True)
        login_url = f"{origin}/ui/login?key={approver_token}"
        saved = False
        if approver_token and approver_key_fd is not None:
            hand_off_key(approver_key_fd, origin, approver_token)
            print("approver UI: sign-in key handed to the host process", flush=True)
        elif approver_token:
            saved = keep_link(login_url)
            if not saved and approver_token_generated:
                raise ApprovalServiceError(
                    "could not save the approver sign-in link; set "
                    f"{APPROVAL_DECISION_TOKEN_ENV} to choose the approver "
                    "token yourself, or pass --approver-key-fd"
                )
            print(
                "approver UI: run `clauz3 login-url` to open it in your browser"
                if saved
                else "approver UI: sign in at /ui/login?key=<approver-token>; set "
                f"{APPROVAL_DECISION_TOKEN_ENV} to choose the token yourself",
                flush=True,
            )
        try:
            # The access log would record each /ui/login?key=<token> request.
            uvicorn.Server(uvicorn.Config(app, access_log=False)).run(
                sockets=[listener]
            )
        finally:
            if saved:
                forget_link(login_url)
