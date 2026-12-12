"""The host's side of auth: consent, the grant store, refresh and revocation.

Programs reach this only through the trusted ``connect`` effect
(``stdlib:auth``), which returns a status; trusted library code reaches it
through :func:`clauz3.auth.access_token`. Tokens never leave this module
except as that return value to trusted code.
"""

import math
import os
import socket
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any, Literal

from clauz3.auth import oauth
from clauz3.auth.consent import (
    CallbackReceiver,
    CallbackResult,
    ConsentPresenter,
    HostPresenter,
    LocalCallbackReceiver,
    SharedReceiver,
    TokenPrompt,
    default_receiver,
    new_state,
    release_inherited,
)
from clauz3.auth.spec import AuthError, AuthSpec, auth_spec, find_spec_for, specs_for
from clauz3.auth.store import Grant, GrantStore, RegisteredClient, Secrets

ConnectStatus = Literal["connected", "not_connected", "denied"]
CONNECT_STATUSES: tuple[ConnectStatus, ...] = ("connected", "not_connected", "denied")
#: How long ``connect`` waits for the user. Providers' consent can take
#: several pages and a sign-in; 15 minutes leaves room for that.
DEFAULT_TIMEOUT_SECONDS = 900.0
TIMEOUT_ENV = "CLAUZ3_AUTH_CONSENT_TIMEOUT_SECONDS"
#: How much longer the callback keeps listening after ``connect`` returned
#: ``not_connected``, so a user who finishes late is still connected.
DEFAULT_LINGER_SECONDS = 900.0
LINGER_ENV = "CLAUZ3_AUTH_CONSENT_LINGER_SECONDS"
#: Callback errors meaning the provider no longer knows the client.
CLIENT_REJECTED = frozenset(
    {"invalid_client", "unauthorized_client", "invalid_redirect_uri"}
)
#: RFC 6749 4.1.2.1 errors meaning "try again later": the program sees
#: ``not_connected``, a value its contracts can reason about.
TRANSIENT_ERRORS = frozenset({"server_error", "temporarily_unavailable"})
CLIENT_NAME = "Clauz3"


class NotConnectedError(RuntimeError):
    """An effect needs a scope the user has not granted.

    Its message starts ``not connected (<scope>)`` and :meth:`to_dict` gives
    the structured form the run output and the UI use to offer a Connect
    card, never a shell command.

    >>> str(NotConnectedError("notes", "read", "Notes"))
    'not connected (read): Notes needs read access. Connect it on the Libraries \
page, or run a program that calls connect("notes", "read").'
    >>> NotConnectedError("notes", "read", "Notes").to_dict()["error"]
    'not_connected'
    """

    def __init__(self, service: str, scope: str, title: str, reason: str = "") -> None:
        detail = f" {reason}." if reason else ""
        super().__init__(
            f"not connected ({scope}): {title} needs {scope} access.{detail} "
            "Connect it on the Libraries page, or run a program that calls "
            f'connect("{service}", "{scope}").'
        )
        self.service = service
        self.scope = scope
        self.title = title

    def to_dict(self) -> dict[str, str]:
        return {
            "error": "not_connected",
            "service": self.service,
            "scope": self.scope,
            "title": self.title,
        }


class ClientRejected(oauth.OAuthError):
    """The provider refused a registered client; register again."""


def _seconds_env(name: str, default: float) -> float:
    """A positive number of seconds from the environment.

    >>> _seconds_env("CLAUZ3_UNSET_FOR_DOCTEST", 900.0)
    900.0
    """
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    value = float(raw)
    if not math.isfinite(value) or value <= 0:
        raise AuthError(f"{name} must be a positive number of seconds")
    return value


@dataclass
class Host:
    """Where consent is shown, where the user returns, and where grants live.

    ``timeout`` (how long ``connect`` waits) and ``linger`` (how much longer
    the callback keeps listening afterwards) default to
    ``CLAUZ3_AUTH_CONSENT_TIMEOUT_SECONDS`` and
    ``CLAUZ3_AUTH_CONSENT_LINGER_SECONDS``, 15 minutes each.
    """

    presenter: ConsentPresenter = field(default_factory=HostPresenter)
    receiver_factory: Callable[[], CallbackReceiver] = default_receiver
    store: GrantStore = field(default_factory=GrantStore)
    timeout: float | None = None
    linger: float | None = None
    #: The run's trusted roots (``.../<domain>/trusted``): the only
    #: manifests a service may be declared by. ``None`` resolves nothing.
    trusted_roots: list[Path] | None = None
    #: Flows whose ``connect`` already returned ``not_connected`` but whose
    #: callback is still listening; :func:`finish_pending` completes them.
    pending: list["Flow"] = field(default_factory=list)

    def consent_timeout(self) -> float:
        if self.timeout is not None:
            return self.timeout
        return _seconds_env(TIMEOUT_ENV, DEFAULT_TIMEOUT_SECONDS)

    def consent_linger(self) -> float:
        if self.linger is not None:
            return self.linger
        return _seconds_env(LINGER_ENV, DEFAULT_LINGER_SECONDS)


_current = Host()
_lock = threading.Lock()


def configure(host: Host) -> Host:
    """Replace the process's host (the workspace server, tests); return the old."""
    global _current
    with _lock:
        previous, _current = _current, host
    return previous


def trust_roots(roots: Iterable[Path]) -> None:
    """Make ``roots`` the trusted roots services resolve from in this process."""
    current().trusted_roots = [Path(root).resolve() for root in roots]


def current() -> Host:
    with _lock:
        return _current


@dataclass(frozen=True)
class Handoff:
    """A flow's state, enough for the session bridge to finish it.

    It travels only on the run worker's private progress channel, never in
    the run record or program output: ``verifier`` is the PKCE secret.

    >>> h = Handoff("notes", "read", "st", "Grant Notes read access", ("read",))
    >>> Handoff.from_dict(h.to_dict()) == h
    True
    """

    service: str
    scope: str
    state: str
    grant: str
    wanted: tuple[str, ...]
    client_id: str | None = None
    redirect_uri: str | None = None
    verifier: str | None = None
    #: The token page's one-time nonce, if the worker already served it, so a
    #: paste submitted from that page is still accepted after takeover.
    nonce: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "wanted": list(self.wanted)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Handoff":
        """Rebuild a handoff, refusing missing, unknown or mistyped fields.

        >>> Handoff.from_dict({"service": "notes"})
        Traceback (most recent call last):
        ...
        ValueError: invalid consent handoff
        """
        names = {f.name for f in fields(cls)}
        required = {"service", "scope", "state", "grant", "wanted"}
        if not required <= data.keys() <= names or not all(
            isinstance(data[k], str)
            or (k == "wanted" and isinstance(data[k], list))
            or (data[k] is None and k not in required)
            for k in data
        ):
            raise ValueError("invalid consent handoff")
        return cls(**{**data, "wanted": tuple(str(w) for w in data["wanted"])})


@dataclass
class Flow:
    """One consent flow, started and waiting for the user's return."""

    spec: AuthSpec
    scope: str
    url: str
    #: Plain words for everything the consent page asks for.
    grant: str
    _finish: Callable[[float], ConnectStatus | None]
    _receiver: CallbackReceiver
    #: What another process needs to take the flow over.
    handoff: "Handoff"

    def attempt(self, timeout: float) -> ConnectStatus | None:
        """Wait up to ``timeout``; ``None`` leaves the callback listening."""
        try:
            status = self._finish(timeout)
        except BaseException:
            self._receiver.close()
            raise
        if status is not None:
            self._receiver.close()
        return status

    def finish(self, timeout: float) -> ConnectStatus:
        try:
            return self._finish(timeout) or "not_connected"
        finally:
            self._receiver.close()

    def cancel(self) -> None:
        """Stop accepting the user's return; a waiting :meth:`finish` times out."""
        self._receiver.close()


def _supersede(spec: AuthSpec, host: Host, client_id: str | None) -> None:
    """Revoke another library's grant that a new grant is about to replace.

    Called only once the new grant has been obtained, so a program that
    merely asks, and is then denied, leaves the other library connected.

    Nothing is revoked at the provider when the stored grant has the same
    identity, or was issued to the same client: RFC 7009 2.1 lets a provider
    revoke the whole authorization (Google revokes every token the client
    holds), which would kill the tokens just obtained. Such a grant is
    simply overwritten when the new one is saved.
    """
    previous = host.store.get(spec.service)
    if previous is None or previous.identity == spec.identity():
        return
    if client_id is not None and previous.client_id == client_id:
        return
    revoke(spec.service, host)


def grant_for(spec: AuthSpec, store: GrantStore) -> Grant | None:
    """The service's grant, if it was made through this library and provider.

    A grant obtained through another library that uses the same service name
    counts as absent, so its token never reaches this library.
    """
    grant = store.get(spec.service)
    if grant is None or grant.identity != spec.identity():
        return None
    return grant


def status_for(spec: AuthSpec, scope: str, store: GrantStore) -> bool:
    """Whether ``scope`` is granted with a usable or refreshable token."""
    grant = grant_for(spec, store)
    if grant is None or not grant.covers(scope):
        return False
    secrets = store.secrets(grant)
    if secrets is None:
        return False
    return not grant.expired() or secrets.refresh_token is not None


def live_scopes(spec: AuthSpec, store: GrantStore) -> frozenset[str]:
    """Scopes held by a grant that still works; an expired, unrefreshable
    grant keeps nothing, so a new request cannot quietly re-ask for it."""
    return frozenset(s for s in spec.scopes if status_for(spec, s, store))


def start(spec: AuthSpec, scope: str, host: Host) -> Flow:
    """Begin consent for ``scope``; the caller shows ``Flow.url`` and finishes."""
    spec.scope(scope)
    receiver = host.receiver_factory()
    try:
        return _start(spec, scope, host, receiver)
    except BaseException:
        # No Flow owns the listener yet, so nothing else would close it.
        receiver.close()
        raise


def _token_prompt(spec: AuthSpec, grant_text: str) -> TokenPrompt:
    assert spec.token is not None
    return TokenPrompt(
        title=spec.title,
        grant=grant_text,
        instructions=spec.token.instructions,
        documentation=spec.token.documentation,
    )


def _start(spec: AuthSpec, scope: str, host: Host, receiver: CallbackReceiver) -> Flow:
    state = new_state()
    if spec.kind == "token":
        # A pasted token replaces the old one, so it carries only this scope.
        grant_text = spec.describe(scope)
        url = receiver.token_page(state, _token_prompt(spec, grant_text))
        handoff = Handoff(
            service=spec.service,
            scope=scope,
            state=state,
            grant=grant_text,
            wanted=tuple(sorted(spec.closure([scope]))),
        )
        return Flow(
            spec,
            scope,
            url,
            grant_text,
            _finisher(spec, handoff, receiver, host),
            receiver,
            handoff,
        )

    assert spec.oauth is not None
    config = spec.oauth
    # Keep what a working grant already holds, and say so on the consent text.
    kept = live_scopes(spec, host.store) - spec.closure([scope])
    wanted = spec.closure([scope, *kept])
    grant_text = spec.describe(scope, keeping=kept)
    receiver.expect(state)
    client = _client(spec, host, receiver.redirect_uri)
    verifier, challenge = oauth.pkce_pair() if config.pkce else (None, None)
    url = oauth.authorization_url(
        config,
        client_id=client.client_id,
        redirect_uri=receiver.redirect_uri,
        scopes=spec.provider_scopes(wanted),
        state=state,
        challenge=challenge,
    )
    handoff = Handoff(
        service=spec.service,
        scope=scope,
        state=state,
        grant=grant_text,
        wanted=tuple(sorted(wanted)),
        client_id=client.client_id,
        redirect_uri=receiver.redirect_uri,
        verifier=verifier,
    )
    return Flow(
        spec,
        scope,
        url,
        grant_text,
        _finisher(spec, handoff, receiver, host),
        receiver,
        handoff,
    )


def _finisher(
    spec: AuthSpec, handoff: Handoff, receiver: CallbackReceiver, host: Host
) -> Callable[[float], ConnectStatus | None]:
    """Wait for the user's return to ``handoff``'s flow and store the grant."""
    state, scope = handoff.state, handoff.scope
    if spec.kind == "token":

        def finish_token(timeout: float) -> ConnectStatus | None:
            result = receiver.wait(state, timeout)
            if result is None:
                return None
            if result.error is not None or result.token is None:
                return "denied"
            return save_token(spec, scope, result.token, host)

        return finish_token

    config = spec.oauth
    assert config is not None
    assert handoff.client_id is not None and handoff.redirect_uri is not None
    client_id, redirect_uri = handoff.client_id, handoff.redirect_uri
    wanted = frozenset(handoff.wanted)

    def finish_oauth(timeout: float) -> ConnectStatus | None:
        result = receiver.wait(state, timeout)
        if result is None:
            return None
        if result.error in TRANSIENT_ERRORS:
            return "not_connected"
        if result.error == "access_denied":
            return "denied"
        if result.error in CLIENT_REJECTED:
            raise ClientRejected(result.error, "the provider refused the client")
        code = _code(result)
        try:
            token = oauth.exchange_code(
                config,
                client_id=client_id,
                code=code,
                redirect_uri=redirect_uri,
                verifier=handoff.verifier,
                client_secret=host.store.client_secret(spec.service, client_id),
            )
        except oauth.OAuthError as exc:
            if exc.code != "invalid_client":
                raise
            raise ClientRejected(exc.code, "the provider refused the client") from exc
        # The provider may grant less than asked (RFC 6749 section 5.1).
        granted = spec.granted_by(token.scope, wanted)
        if granted:
            _supersede(spec, host, client_id)
            host.store.save(
                Grant(
                    service=spec.service,
                    kind="oauth",
                    scopes=tuple(sorted(granted)),
                    backend="",
                    granted_at=time.time(),
                    expires_at=_expiry(token.expires_in),
                    client_id=client_id,
                    token_url=config.token_url,
                    revocation_url=config.revocation_url,
                    resource=config.resource,
                    identity=spec.identity(),
                ),
                Secrets(token.access_token, token.refresh_token),
            )
        return "connected" if scope in granted else "denied"

    return finish_oauth


def resume(
    spec: AuthSpec, handoff: Handoff, receiver: CallbackReceiver, host: Host
) -> Flow:
    """Take over a flow another process started, on the same callback socket."""
    if spec.kind == "token":
        receiver.token_page(handoff.state, _token_prompt(spec, handoff.grant))
        if handoff.nonce is not None:
            receiver.adopt_nonce(handoff.state, handoff.nonce)
    else:
        receiver.expect(handoff.state)
    return Flow(
        spec,
        handoff.scope,
        "",
        handoff.grant,
        _finisher(spec, handoff, receiver, host),
        receiver,
        handoff,
    )


def linger(
    sock: socket.socket,
    handoffs: list[dict[str, Any]],
    trusted_roots: list[Path],
    host: Host | None = None,
) -> list[tuple[str, str]]:
    """Finish flows a run worker handed over, serving its callback socket.

    The session bridge runs this on a thread after a run exits, so a user
    still on the provider's consent pages is connected without holding up
    the agent's turn. Returns each service with how its flow ended.
    """
    chosen = host or current()
    # Not serving yet: a return that is already queued on the socket must
    # find its flow's state registered, or it would be refused.
    with LocalCallbackReceiver(sock=sock, serve=False) as receiver:
        specs = specs_for(trusted_roots)
        # Each flow gets a view whose close() does nothing: finishing one
        # flow must not stop the listener the others are still waiting on.
        taken = [Handoff.from_dict(h) for h in handoffs]
        flows = [
            resume(specs[h.service], h, SharedReceiver(receiver), chosen)
            for h in taken
            if h.service in specs
        ]
        receiver.serve()
        # A library removed mid-run declares the service no more: say so.
        dropped = [
            (h.service, "error: no trusted library declares this service now")
            for h in taken
            if h.service not in specs
        ]
        return dropped + _finish_all(flows, chosen)


def _client(spec: AuthSpec, host: Host, redirect_uri: str) -> RegisteredClient:
    """The declared client, or the one registered before, or a new one.

    A registration is kept per service and registration endpoint, so a
    provider sees one Clauz3 app however often the user connects.
    """
    config = spec.oauth
    assert config is not None
    if config.client_id is not None:
        return RegisteredClient(config.client_id)
    assert config.registration_url is not None
    stored = host.store.client(spec.service, config.registration_url)
    if stored is not None:
        return stored
    client = oauth.register_client(config, redirect_uri=redirect_uri, name=CLIENT_NAME)
    host.store.save_client(spec.service, config.registration_url, client)
    return client


def forget_client(spec: AuthSpec, host: Host) -> bool:
    """Drop a rejected registration; ``False`` when the client is declared."""
    config = spec.oauth
    if config is None or config.client_id is not None:
        return False
    assert config.registration_url is not None
    host.store.forget_client(spec.service, config.registration_url)
    return True


def _code(result: CallbackResult) -> str:
    if result.error is not None:
        raise oauth.OAuthError(result.error, "the provider refused authorization")
    if not result.code:
        raise oauth.OAuthError("invalid_request", "the callback carried no code")
    return result.code


def _expiry(expires_in: float | None) -> float | None:
    return time.time() + expires_in if expires_in is not None else None


def connect(spec: AuthSpec, scope: str, host: Host | None = None) -> ConnectStatus:
    """Ask the user to grant ``scope``; wait for them; return only a status."""
    chosen = host or current()
    if status_for(spec, scope, chosen.store):
        return "connected"
    for retry in (False, True):
        flow = start(spec, scope, chosen)
        chosen.presenter.present(flow.url, grant=flow.grant)
        try:
            status = flow.attempt(chosen.consent_timeout())
        except ClientRejected:
            # A stored registration the provider deleted: register once more.
            if retry or not forget_client(spec, chosen):
                raise
            continue
        if status is None:
            with _lock:
                chosen.pending.append(flow)
            return "not_connected"
        return status
    raise AssertionError("unreachable")


def has_pending(host: Host | None = None) -> bool:
    chosen = host or current()
    with _lock:
        return bool(chosen.pending)


def take_pending(host: Host | None = None) -> list[Flow]:
    chosen = host or current()
    with _lock:
        flows = list(chosen.pending)
        chosen.pending.clear()
    return flows


def hand_off_pending(
    host: Host | None = None,
) -> tuple[list[dict[str, Any]], list[tuple[str, str]]]:
    """Stop listening here and describe unfinished flows for the bridge.

    A flow whose user returned while the server was stopping is finished
    here. Returns the handoffs and the flows finished this way.
    """
    chosen = host or current()
    release_inherited()
    handoffs: list[dict[str, Any]] = []
    finished: list[tuple[str, str]] = []
    for flow in take_pending(chosen):
        try:
            status = flow.attempt(0)
        except Exception as exc:
            # The program has returned; report the flow, keep handing off.
            finished.append((flow.spec.service, f"error: {exc}"))
            continue
        if status is None:
            nonce = flow._receiver.form_nonce(flow.handoff.state)
            handoffs.append(replace(flow.handoff, nonce=nonce).to_dict())
        else:
            finished.append((flow.spec.service, status))
    return handoffs, finished


def finish_pending(host: Host | None = None) -> list[tuple[str, str]]:
    """Wait, up to the linger period, for flows ``connect`` gave up on."""
    chosen = host or current()
    return _finish_all(take_pending(chosen), chosen)


def _finish_all(flows: list[Flow], host: Host) -> list[tuple[str, str]]:
    """Finish flows side by side, each as soon as its user returns.

    Concurrent, not one after another: an authorization code expires within
    minutes, so a second service's return must not wait on the first's.
    """
    deadline = time.monotonic() + host.consent_linger()

    def finish(flow: Flow) -> tuple[str, str]:
        remaining = max(0.0, deadline - time.monotonic())
        try:
            outcome: str = flow.finish(remaining)
        except ClientRejected as exc:
            forget_client(flow.spec, host)
            outcome = f"error: {exc}"
        except Exception as exc:
            # A worker thread after the program returned: report each flow's
            # failure (a keyring error, a provider error) as its outcome so
            # one flow cannot take the others down with it.
            outcome = f"error: {exc}"
        return flow.spec.service, outcome

    if not flows:
        return []
    with ThreadPoolExecutor(max_workers=len(flows)) as pool:
        return list(pool.map(finish, flows))


def connect_service(service: str, scope: str) -> ConnectStatus:
    """The ``connect`` effect's body: resolve the service, then :func:`connect`.

    The service resolves only from the trusted roots ``clauz3 run`` set with
    :func:`trust_roots`; a caller of :func:`clauz3.runner.run_source` that
    never sets them gets an :class:`AuthError`, by design.
    """
    host = current()
    return connect(find_spec_for(service, host.trusted_roots), scope, host)


def save_token(
    spec: AuthSpec, scope: str, token: str, host: Host | None = None
) -> ConnectStatus:
    """Store a pasted personal access token for ``scope`` after checking it."""
    chosen = host or current()
    if spec.kind != "token" or spec.token is None:
        raise AuthError(f"{spec.service} connects with OAuth, not a pasted token")
    spec.scope(scope)
    cleaned = token.strip()
    if not cleaned or any(c in cleaned for c in "\r\n\0"):
        raise AuthError("paste a single-line access token")
    validation = spec.token.validation_url
    if validation is not None and not oauth.check_bearer(validation, cleaned):
        return "denied"
    wanted = spec.closure([scope])
    _supersede(spec, chosen, None)
    chosen.store.save(
        Grant(
            service=spec.service,
            kind="token",
            scopes=tuple(sorted(wanted)),
            backend="",
            granted_at=time.time(),
            identity=spec.identity(),
        ),
        Secrets(cleaned),
    )
    return "connected"


def access_token(
    service: str,
    *,
    effect: str,
    host: Host | None = None,
    trusted_roots: Iterable[Path] | None = None,
) -> str:
    """A current access token for ``effect``, which must be granted its scope."""
    chosen = host or current()
    roots = trusted_roots if trusted_roots is not None else chosen.trusted_roots
    spec = find_spec_for(service, roots)
    scope = spec.scope_for_effect(effect)
    grant = grant_for(spec, chosen.store)
    if grant is None or not grant.covers(scope):
        raise NotConnectedError(service, scope, spec.title)
    secrets = chosen.store.secrets(grant)
    if secrets is None:
        chosen.store.delete(service)
        raise NotConnectedError(
            service, scope, spec.title, "Its saved token is missing"
        )
    if not grant.expired():
        return secrets.access_token
    if secrets.refresh_token is None or grant.token_url is None or not grant.client_id:
        chosen.store.delete(service)
        raise NotConnectedError(service, scope, spec.title, "Its access expired")
    try:
        token = oauth.refresh(
            grant.token_url,
            client_id=grant.client_id,
            refresh_token=secrets.refresh_token,
            resource=grant.resource,
            client_secret=chosen.store.client_secret(service, grant.client_id),
        )
    except oauth.OAuthError as exc:
        if exc.code not in ("invalid_grant", "invalid_client"):
            raise
        if exc.code == "invalid_client":
            forget_client(spec, chosen)
        if not chosen.store.delete_if_refresh(service, secrets.refresh_token):
            # Another process refreshed first and rotated the refresh token
            # this one used: use the grant it saved.
            rotated = grant_for(spec, chosen.store)
            fresh = chosen.store.secrets(rotated) if rotated is not None else None
            if rotated is not None and fresh is not None and not rotated.expired():
                return fresh.access_token
        raise NotConnectedError(
            service, scope, spec.title, "Its access was revoked or expired"
        ) from exc
    chosen.store.save(
        replace(grant, expires_at=_expiry(token.expires_in)),
        Secrets(token.access_token, token.refresh_token or secrets.refresh_token),
    )
    return token.access_token


@dataclass(frozen=True)
class Revoked:
    """What :func:`revoke` did; ``provider_error`` is set when the provider
    refused or could not be reached, after the local grant was deleted."""

    removed: bool
    provider_error: str | None = None


def revoke(service: str, host: Host | None = None) -> Revoked:
    """Forget the grant, then revoke its tokens at the provider if it can.

    The local grant goes first: the user asked to disconnect, and a provider
    outage must not leave the service connected here.
    """
    chosen = host or current()
    grant = chosen.store.get(service)
    if grant is None:
        return Revoked(removed=False)
    secrets = chosen.store.secrets(grant)
    chosen.store.delete(service)
    if secrets is None or not grant.revocation_url or not grant.client_id:
        return Revoked(removed=True)
    for token in (secrets.refresh_token, secrets.access_token):
        if token is None:
            continue
        try:
            oauth.revoke(
                grant.revocation_url,
                client_id=grant.client_id,
                token=token,
                client_secret=chosen.store.client_secret(service, grant.client_id),
            )
        except (oauth.OAuthError, OSError) as exc:
            return Revoked(removed=True, provider_error=str(exc))
    return Revoked(removed=True)


def connection_status(
    spec: AuthSpec, store: GrantStore | None = None
) -> dict[str, Any]:
    """Non-secret status for the Libraries page and ``clauz3 credentials list``."""
    chosen = store or current().store
    stored = chosen.get(spec.service)
    grant = grant_for(spec, chosen)
    granted = [s for s in spec.scopes if grant is not None and grant.covers(s)]
    usable = any(status_for(spec, s, chosen) for s in granted)
    return {
        "service": spec.service,
        "title": spec.title,
        "kind": spec.kind,
        "domain": spec.domain,
        "documentation": spec.documentation
        or (spec.token.documentation if spec.token else None),
        "instructions": spec.token.instructions if spec.token else None,
        "scopes": [
            {
                "name": scope.name,
                "description": scope.description,
                "includes": list(scope.includes),
            }
            for scope in spec.scopes.values()
        ],
        "connected": usable,
        "granted": granted if usable else [],
        "expiresAt": grant.expires_at if grant is not None else None,
        "backend": grant.backend if grant is not None else None,
        "declared": True,
        # A grant for this service name made through a different library.
        "conflict": stored is not None and grant is None,
    }


def connections(
    manifests: Iterable[Mapping[str, Any]], store: GrantStore | None = None
) -> dict[str, dict[str, Any]]:
    """Status of every service the manifests declare, and of stored grants.

    A grant whose library is not visible here (removed, or installed in
    another project) is still listed, so it can be found and revoked.
    """
    chosen = store or current().store
    result: dict[str, dict[str, Any]] = {}
    for manifest in manifests:
        spec = auth_spec(manifest)
        if spec is not None:
            result[spec.service] = connection_status(spec, chosen)
    for grant in chosen.grants():
        if grant.service not in result:
            result[grant.service] = {
                "service": grant.service,
                "title": grant.service,
                "kind": grant.kind,
                "connected": True,
                "granted": list(grant.scopes),
                "expiresAt": grant.expires_at,
                "backend": grant.backend,
                "declared": False,
            }
    return dict(sorted(result.items()))
