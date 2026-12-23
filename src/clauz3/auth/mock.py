"""An offline OAuth and personal-access-token provider for tests and demos.

:class:`MockProvider` serves, on 127.0.0.1:

* ``/authorize``: approves or denies at once (``decision``) and redirects to
  the client's ``redirect_uri``, as a provider's consent page would;
* ``/token``: authorization-code exchange with PKCE checks, and refresh with
  rotation;
* ``/register``: RFC 7591 dynamic client registration;
* ``/revoke``: RFC 7009 revocation;
* ``/moved``: redirects to ``/me``, to check bearer tokens are not forwarded;
* ``/me``: accepts a current access token or a known personal token;
* ``/notes``: a tiny notes API for the ``examples/notes-service`` library,
  reading with ``notes.read`` and adding with ``notes.write``.

:class:`FollowPresenter` and :class:`PastePresenter` stand in for the user's
browser: one follows the consent redirect, the other submits the token form.
No real service or credential is involved.
"""

import base64
import hashlib
import json
import re
import secrets
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Literal, Self
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen


@dataclass
class _Code:
    client_id: str
    redirect_uri: str
    scope: str
    challenge: str | None
    resource: str | None = None


@dataclass
class MockState:
    decision: Literal["approve", "deny"] = "approve"
    expires_in: int = 3600
    clients: set[str] = field(default_factory=lambda: {"mock-client"})
    personal_tokens: set[str] = field(default_factory=set)
    codes: dict[str, _Code] = field(default_factory=dict)
    access: dict[str, str] = field(default_factory=dict)  # token -> scope
    refresh: dict[str, str] = field(default_factory=dict)  # token -> scope
    revoked: list[str] = field(default_factory=list)
    authorize_requests: list[dict[str, str]] = field(default_factory=list)
    refreshes: int = 0
    #: Each dynamic registration's client_id, in order.
    registrations: list[str] = field(default_factory=list)
    #: Issue a client_secret with each registration, and require it after.
    issue_client_secrets: bool = False
    client_secrets: dict[str, str] = field(default_factory=dict)
    #: When set, the provider acts as an MCP server's authorization server:
    #: every authorization, exchange and refresh must name this resource
    #: (RFC 8707), or it answers ``invalid_target``.
    required_resource: str | None = None
    #: The ``resource`` each token request carried, in order (None if absent).
    token_resources: list[str | None] = field(default_factory=list)
    refresh_resource: dict[str, str | None] = field(default_factory=dict)
    #: Revoke like Google: revoking any token kills every token the client
    #: holds (RFC 7009 2.1 allows revoking the whole authorization).
    revoke_whole_client: bool = False
    token_client: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=lambda: ["buy milk"])


class MockProvider:
    def __init__(self, port: int = 0) -> None:
        self.state = MockState()
        self._lock = threading.Lock()
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                url = urlsplit(self.path)
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                if url.path == "/authorize":
                    self._redirect(provider._authorize(query))
                elif url.path == "/notes":
                    if provider.allows(self._bearer(), "notes.read"):
                        self._json(200, {"notes": list(provider.state.notes)})
                    else:
                        self._json(403, {"error": "insufficient_scope"})
                elif url.path == "/moved":
                    self._redirect(provider.url + "/me")
                elif url.path == "/me":
                    ok = provider.accepts(self._bearer())
                    self._json(
                        200 if ok else 401, {"ok": ok} if ok else {"error": "no"}
                    )
                else:
                    self._json(404, {"error": "not_found"})

            def do_POST(self) -> None:
                url = urlsplit(self.path)
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if url.path == "/register":
                    client_id = "dyn-" + secrets.token_hex(4)
                    issued: dict[str, object] = {"client_id": client_id}
                    with provider._lock:
                        provider.state.clients.add(client_id)
                        provider.state.registrations.append(client_id)
                        if provider.state.issue_client_secrets:
                            secret = "cs-" + secrets.token_hex(8)
                            provider.state.client_secrets[client_id] = secret
                            issued["client_secret"] = secret
                    self._json(201, {**json.loads(body), **issued})
                    return
                if url.path == "/notes":
                    if provider.allows(self._bearer(), "notes.write"):
                        with provider._lock:
                            provider.state.notes.append(json.loads(body)["text"])
                        self._json(201, {})
                    else:
                        self._json(403, {"error": "insufficient_scope"})
                    return
                form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
                if url.path == "/token":
                    status, payload = provider._token(form)
                    self._json(status, payload)
                elif url.path == "/revoke":
                    with provider._lock:
                        token = form.get("token", "")
                        provider.state.revoked.append(token)
                        doomed = {token}
                        client = provider.state.token_client.get(token)
                        if provider.state.revoke_whole_client and client:
                            doomed |= {
                                t
                                for t, c in provider.state.token_client.items()
                                if c == client
                            }
                        for gone in doomed:
                            provider.state.access.pop(gone, None)
                            provider.state.refresh.pop(gone, None)
                    self._json(200, {})
                else:
                    self._json(404, {"error": "not_found"})

            def _bearer(self) -> str:
                return self.headers.get("Authorization", "").removeprefix("Bearer ")

            def _redirect(self, location: str) -> None:
                self.send_response(302)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _json(self, status: int, payload: dict[str, object]) -> None:
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host!s}:{port}"

    def accepts(self, token: str) -> bool:
        with self._lock:
            return token in self.state.access or token in self.state.personal_tokens

    def forget_clients(self) -> None:
        """Delete every registered client, as a provider cleaning up apps."""
        with self._lock:
            self.state.clients = {"mock-client"}
            self.state.client_secrets.clear()

    def allows(self, token: str, scope: str) -> bool:
        """Whether ``token`` is a current access token granted ``scope``."""
        with self._lock:
            granted = self.state.access.get(token)
            if granted is None:
                return token in self.state.personal_tokens
            return scope in granted.split()

    def _authorize(self, query: dict[str, str]) -> str:
        redirect = query["redirect_uri"]
        state = query.get("state", "")
        with self._lock:
            self.state.authorize_requests.append(query)
            required = self.state.required_resource
            if required is not None and query.get("resource") != required:
                return (
                    redirect
                    + "?"
                    + urlencode({"error": "invalid_target", "state": state})
                )
            if self.state.decision == "deny":
                return (
                    redirect
                    + "?"
                    + urlencode({"error": "access_denied", "state": state})
                )
            if query.get("client_id") not in self.state.clients:
                return (
                    redirect
                    + "?"
                    + urlencode({"error": "unauthorized_client", "state": state})
                )
            code = secrets.token_urlsafe(16)
            self.state.codes[code] = _Code(
                client_id=query["client_id"],
                redirect_uri=redirect,
                scope=query.get("scope", ""),
                challenge=query.get("code_challenge"),
                resource=query.get("resource"),
            )
        return redirect + "?" + urlencode({"code": code, "state": state})

    def _issue(
        self, scope: str, resource: str | None, client_id: str
    ) -> dict[str, object]:
        access = "at-" + secrets.token_hex(8)
        refresh = "rt-" + secrets.token_hex(8)
        self.state.token_client[access] = client_id
        self.state.token_client[refresh] = client_id
        self.state.access[access] = scope
        self.state.refresh[refresh] = scope
        self.state.refresh_resource[refresh] = resource
        return {
            "access_token": access,
            "refresh_token": refresh,
            "token_type": "Bearer",
            "expires_in": self.state.expires_in,
            "scope": scope,
        }

    def _token(self, form: dict[str, str]) -> tuple[int, dict[str, object]]:
        with self._lock:
            resource = form.get("resource")
            self.state.token_resources.append(resource)
            client_id = form.get("client_id", "")
            if client_id not in self.state.clients or self.state.client_secrets.get(
                client_id
            ) not in (None, form.get("client_secret")):
                return 401, {"error": "invalid_client"}
            required = self.state.required_resource
            if required is not None and resource != required:
                return 400, {"error": "invalid_target"}
            if form.get("grant_type") == "authorization_code":
                grant = self.state.codes.pop(form.get("code", ""), None)
                if (
                    grant is None
                    or grant.client_id != form.get("client_id")
                    or grant.redirect_uri != form.get("redirect_uri")
                    or grant.resource != resource
                ):
                    return 400, {"error": "invalid_grant"}
                if grant.challenge is not None:
                    verifier = form.get("code_verifier", "")
                    digest = hashlib.sha256(verifier.encode()).digest()
                    expected = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
                    if expected != grant.challenge:
                        return 400, {"error": "invalid_grant"}
                return 200, self._issue(grant.scope, resource, client_id)
            if form.get("grant_type") == "refresh_token":
                token = form.get("refresh_token", "")
                scope = self.state.refresh.pop(token, None)
                if scope is None or self.state.refresh_resource.get(token) != resource:
                    return 400, {"error": "invalid_grant"}
                self.state.refreshes += 1
                return 200, self._issue(scope, resource, client_id)
        return 400, {"error": "unsupported_grant_type"}

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()


class FollowPresenter:
    """Act as the user's browser: open the consent page and follow its redirect."""

    def __init__(self) -> None:
        self.shown: list[tuple[str, str]] = []

    def present(self, url: str, *, grant: str) -> None:
        self.shown.append((url, grant))
        with urlopen(url, timeout=10) as response:  # noqa: S310
            response.read()


class PastePresenter:
    """Act as the user: paste ``token`` into the host's token page, or cancel."""

    def __init__(self, token: str | None) -> None:
        self.token = token
        self.shown: list[tuple[str, str]] = []

    def present(self, url: str, *, grant: str) -> None:
        self.shown.append((url, grant))
        state = parse_qs(urlsplit(url).query)["state"][0]
        # Open the page first, as a person would: it carries the form nonce.
        with urlopen(url, timeout=10) as response:  # noqa: S310
            page = response.read().decode()
        nonce = re.search(r'name="nonce" value="([^"]+)"', page)
        assert nonce is not None
        fields = {"state": state, "nonce": nonce.group(1), "action": "deny"}
        if self.token is not None:
            fields |= {"token": self.token, "action": "save"}
        target = url.split("?", 1)[0]
        request = Request(target, data=urlencode(fields).encode(), method="POST")
        with urlopen(request, timeout=10) as response:  # noqa: S310
            response.read()


def main(argv: list[str] | None = None) -> None:
    """Serve the mock provider, for trying ``examples/notes-service`` by hand.

    ``python -m clauz3.auth.mock`` listens on 127.0.0.1:8719, the address
    the example's manifest and effects name. Consent is approved at once.
    """
    import argparse
    import time

    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("--port", type=int, default=8719)
    args = parser.parse_args(argv)
    with MockProvider(args.port) as provider:
        print(f"mock provider on {provider.url}; press Ctrl-C to stop")
        while True:
            time.sleep(3600)


if __name__ == "__main__":
    main()
