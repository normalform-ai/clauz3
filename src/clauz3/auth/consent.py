"""Where the user consents, and where the provider sends them back.

Two small interfaces separate the consent flow from its surroundings:

* :class:`ConsentPresenter` shows the user a consent page: locally it opens
  the default browser and prints the link; the workspace UI shows the link.
* :class:`CallbackReceiver` owns the redirect URI the provider returns to and
  the page where a personal access token is pasted. Locally that is
  :class:`LocalCallbackReceiver`, a one-flow HTTP server on 127.0.0.1.
  clauz3-cloud can supply its own receiver with a public callback URL by
  implementing the same four members; nothing else in the flow changes.
"""

import os
import secrets
import socket
import sys
import threading
import webbrowser
from dataclasses import dataclass
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Protocol, Self
from urllib.parse import parse_qs, urlencode, urlsplit

CALLBACK_PATH = "/callback"
TOKEN_PATH = "/token"
MAX_FORM_BYTES = 16_000


@dataclass(frozen=True)
class CallbackResult:
    """What came back: an authorization code, a pasted token, or an error."""

    code: str | None = None
    token: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class TokenPrompt:
    """What the token page tells the user."""

    title: str
    grant: str
    instructions: str
    documentation: str | None = None


class CallbackReceiver(Protocol):
    """Receives the user's return from consent; one instance per flow."""

    @property
    def redirect_uri(self) -> str: ...

    def expect(self, state: str) -> None:
        """Accept one return carrying ``state``."""
        ...

    def token_page(self, state: str, prompt: TokenPrompt) -> str:
        """The address of a page where the user pastes a token for ``state``."""
        ...

    def wait(self, state: str, timeout: float) -> CallbackResult | None:
        """The result for ``state``, or ``None`` if the user did not return."""
        ...

    def form_nonce(self, state: str) -> str | None:
        """The nonce of the token page last served for ``state``, if any."""
        ...

    def adopt_nonce(self, state: str, nonce: str) -> None:
        """Accept a token page served by the process this flow came from."""
        ...

    def close(self) -> None: ...


class ConsentPresenter(Protocol):
    def present(self, url: str, *, grant: str) -> None: ...


def new_state() -> str:
    return secrets.token_urlsafe(24)


class BrowserPresenter:
    """Open the consent page in the user's browser and print its link.

    Only for a terminal the user owns: the link carries the flow's ``state``,
    which is all the loopback callback checks, so it must never reach output
    the agent reads (see :class:`HostPresenter`).
    """

    def __init__(self, *, open_browser: bool = True) -> None:
        self.open_browser = open_browser

    def present(self, url: str, *, grant: str) -> None:
        # The link goes to a person's terminal only: when stderr is a pipe,
        # an agent may be the one reading it.
        if sys.stderr.isatty():
            print(
                f"clauz3: {grant}. Open this page to continue: {url}", file=sys.stderr
            )
        else:
            print(
                f"clauz3: {grant}. Continue in the browser window Clauz3 opened.",
                file=sys.stderr,
            )
        if self.open_browser:
            webbrowser.open(url)


#: Progress-only worker event carrying a consent page for the session bridge
#: to open. The link is secret (its ``state`` admits a callback), so it goes
#: on the private progress channel, never into run output or the record.
CONSENT_URL = "consent_url"


class HostPresenter:
    """Show consent the way this process's host allows.

    A run worker under the session bridge (``CLAUZ3_AUTH_CALLBACK_FD`` set
    and a progress channel active) sends the link to the bridge, which opens
    the browser; its stdout and stderr are the agent's run output. Anywhere
    else, the user's own terminal shows the link and the browser opens.
    """

    def present(self, url: str, *, grant: str) -> None:
        from clauz3.diagnostics import proof

        if inherited_callback() and proof.active():
            proof.phase(CONSENT_URL, url=url, grant=grant)
        else:
            BrowserPresenter().present(url, grant=grant)


#: The fd of a loopback listening socket the session bridge hands a run
#: worker, so a consent flow the program stopped waiting for can be finished
#: by the bridge after the worker exits (:func:`clauz3.auth.host.linger`).
CALLBACK_FD_ENV = "CLAUZ3_AUTH_CALLBACK_FD"


def callback_socket() -> socket.socket:
    """A fresh loopback listening socket for one run's consent callbacks."""
    return socket.create_server(("127.0.0.1", 0))


class SharedReceiver:
    """One flow's view of the process's inherited callback server.

    Flows close their receiver when they end; the shared server must keep
    serving the run's other flows, so closing a view does nothing.
    """

    def __init__(self, server: "LocalCallbackReceiver") -> None:
        self._server = server

    @property
    def redirect_uri(self) -> str:
        return self._server.redirect_uri

    def expect(self, state: str) -> None:
        self._server.expect(state)

    def token_page(self, state: str, prompt: "TokenPrompt") -> str:
        return self._server.token_page(state, prompt)

    def wait(self, state: str, timeout: float) -> "CallbackResult | None":
        return self._server.wait(state, timeout)

    def form_nonce(self, state: str) -> str | None:
        return self._server.form_nonce(state)

    def adopt_nonce(self, state: str, nonce: str) -> None:
        self._server.adopt_nonce(state, nonce)

    def close(self) -> None:
        return


_inherited: "LocalCallbackReceiver | None" = None
_inherited_lock = threading.Lock()


def inherited_callback() -> bool:
    """Whether this process serves a callback socket the bridge can take over."""
    return bool(os.environ.get(CALLBACK_FD_ENV))


def default_receiver() -> CallbackReceiver:
    """The run's inherited callback socket, or a fresh loopback listener."""
    global _inherited
    raw = os.environ.get(CALLBACK_FD_ENV)
    if not raw:
        return LocalCallbackReceiver()
    with _inherited_lock:
        if _inherited is None:
            fd = int(raw)
            # Not for the children trusted effects may start.
            os.set_inheritable(fd, False)
            _inherited = LocalCallbackReceiver(sock=socket.socket(fileno=fd))
        return SharedReceiver(_inherited)


def release_inherited() -> None:
    """Stop serving the inherited socket before the bridge takes it over.

    Handler threads finish first, so a return that arrived just now is
    recorded here rather than lost between the two processes.
    """
    with _inherited_lock:
        if _inherited is not None:
            _inherited.close()


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Clauz3</title><style>body{{font:16px system-ui,sans-serif;max-width:36rem;
margin:3rem auto;padding:0 1rem;line-height:1.5}}input{{width:100%;padding:.5rem;
font:inherit}}button{{margin-top:1rem;padding:.5rem 1rem;font:inherit}}</style>
</head><body>{body}</body></html>"""


class LocalCallbackReceiver:
    """A loopback HTTP server for one consent flow (RFC 8252 section 7.3).

    It binds 127.0.0.1 on a free port, accepts only requests carrying a
    state it issued, and stops when closed.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 0,
        *,
        sock: socket.socket | None = None,
        serve: bool = True,
    ) -> None:
        self._results: dict[str, CallbackResult] = {}
        self._prompts: dict[str, TokenPrompt] = {}
        self._nonces: dict[str, str] = {}
        self._ready = threading.Condition()
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                url = urlsplit(self.path)
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                state = query.get("state", "")
                if url.path == CALLBACK_PATH and receiver._expects(state):
                    error = query.get("error")
                    code = query.get("code")
                    receiver._finish(state, CallbackResult(code=code, error=error))
                    self._page(
                        "<h1>You can close this tab</h1><p>"
                        + ("Access was not granted." if error else "Connected.")
                        + " Return to Clauz3.</p>"
                    )
                elif url.path == TOKEN_PATH and state in receiver._prompts:
                    self._page(receiver._token_form(state))
                else:
                    self._page("<h1>Not found</h1>", status=404)

            def do_POST(self) -> None:
                url = urlsplit(self.path)
                raw_length = self.headers.get("Content-Length", "0")
                length = int(raw_length) if raw_length.isdigit() else 0
                if url.path != TOKEN_PATH or not 0 < length <= MAX_FORM_BYTES:
                    self._page("<h1>Not found</h1>", status=404)
                    return
                body = self.rfile.read(length).decode("utf-8", errors="replace")
                form = {k: v[0] for k, v in parse_qs(body).items()}
                state = form.get("state", "")
                if (
                    state not in receiver._prompts
                    or not receiver._expects(state)
                    or not receiver._nonce_matches(state, form.get("nonce", ""))
                ):
                    self._page("<h1>Not found</h1>", status=404)
                    return
                if form.get("action") == "deny":
                    receiver._finish(state, CallbackResult(error="access_denied"))
                    self._page("<h1>Not connected</h1><p>Return to Clauz3.</p>")
                    return
                token = form.get("token", "").strip()
                if not token:
                    self._page(receiver._token_form(state), status=400)
                    return
                receiver._finish(state, CallbackResult(token=token))
                self._page("<h1>Saved</h1><p>You can close this tab.</p>")

            def _page(self, body: str, status: int = 200) -> None:
                payload = PAGE.format(body=body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write(payload)

        if sock is None:
            self._server = ThreadingHTTPServer((host, port), Handler)
        else:
            # A listening socket handed over by the session bridge: the same
            # redirect URI keeps working when the bridge takes over a flow.
            self._server = ThreadingHTTPServer(
                sock.getsockname(), Handler, bind_and_activate=False
            )
            self._server.socket.close()
            self._server.socket = sock
            self._server.server_address = sock.getsockname()
        self._issued: set[str] = set()
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        if serve:
            self._thread.start()

    def serve(self) -> None:
        """Start answering requests; with ``serve=False``, after flows that
        are taken over have registered their states."""
        self._thread.start()

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host!s}:{port}"

    @property
    def redirect_uri(self) -> str:
        return self.base_url + CALLBACK_PATH

    def expect(self, state: str) -> None:
        with self._ready:
            self._issued.add(state)

    def _expects(self, state: str) -> bool:
        with self._ready:
            return state in self._issued and state not in self._results

    def _finish(self, state: str, result: CallbackResult) -> None:
        with self._ready:
            self._results[state] = result
            self._ready.notify_all()

    def token_page(self, state: str, prompt: TokenPrompt) -> str:
        self.expect(state)
        self._prompts[state] = prompt
        return self.base_url + TOKEN_PATH + "?" + urlencode({"state": state})

    def form_nonce(self, state: str) -> str | None:
        return self._nonces.get(state)

    def adopt_nonce(self, state: str, nonce: str) -> None:
        self._nonces[state] = nonce

    def _nonce_matches(self, state: str, nonce: str) -> bool:
        expected = self._nonces.get(state)
        return expected is not None and secrets.compare_digest(expected, nonce)

    def _token_form(self, state: str) -> str:
        """The paste page; its one-time nonce is required to submit it, so a
        blind POST carrying only the state is refused."""
        prompt = self._prompts[state]
        nonce = secrets.token_urlsafe(24)
        self._nonces[state] = nonce
        link = (
            f'<p><a href="{escape(prompt.documentation)}" target="_blank" '
            f'rel="noopener noreferrer">Where to create the token ↗</a></p>'
            if prompt.documentation
            else ""
        )
        return (
            f"<h1>{escape(prompt.grant)}</h1>"
            f"<p>{escape(prompt.instructions)}</p>{link}"
            f'<form method="post" action="{TOKEN_PATH}">'
            f'<input type="hidden" name="state" value="{escape(state)}">'
            f'<input type="hidden" name="nonce" value="{nonce}">'
            f'<label>Access token <input type="password" name="token" '
            f'autocomplete="off" required></label>'
            f'<button name="action" value="save">Save token</button> '
            f'<button name="action" value="deny" formnovalidate>Cancel</button>'
            f"</form><p>Clauz3 keeps the token on this computer and never "
            f"shows it to the agent or the program.</p>"
        )

    def wait(self, state: str, timeout: float) -> CallbackResult | None:
        with self._ready:
            self._ready.wait_for(lambda: state in self._results, timeout=timeout)
            return self._results.get(state)

    def close(self) -> None:
        if self._thread.is_alive():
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
