"""OAuth 2.0 for public clients: PKCE, dynamic registration, exchange, refresh.

Only the standard wire formats (RFC 6749, 7636, 7591, 7009) are spoken here;
which provider, which scopes and where the user consents are the host's
business (:mod:`clauz3.auth.host`).
"""

import base64
import hashlib
import json
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

from clauz3.auth.spec import OAuthConfig
from clauz3.auth.store import RegisteredClient

TIMEOUT_SECONDS = 30
USER_AGENT = "clauz3-auth/1"


class OAuthError(RuntimeError):
    """The provider refused a request; ``code`` is its OAuth error code."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


@dataclass(frozen=True)
class TokenResponse:
    access_token: str
    refresh_token: str | None
    expires_in: float | None
    #: The provider scopes actually granted, when the response says.
    scope: str | None = None


def _secret(client_secret: str | None) -> dict[str, str]:
    """``client_secret_post`` (RFC 6749 2.3.1) for a registered client with a
    secret; public clients send none."""
    return {"client_secret": client_secret} if client_secret is not None else {}


def pkce_pair() -> tuple[str, str]:
    """A fresh (verifier, S256 challenge) pair.

    >>> verifier, challenge = pkce_pair()
    >>> 43 <= len(verifier) <= 128 and "=" not in challenge
    True
    """
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def authorization_url(
    config: OAuthConfig,
    *,
    client_id: str,
    redirect_uri: str,
    scopes: list[str],
    state: str,
    challenge: str | None,
) -> str:
    """The consent page address.

    >>> config = OAuthConfig("https://id.example/authorize", "https://id.example/t")
    >>> authorization_url(config, client_id="c", redirect_uri="http://127.0.0.1:9/cb",
    ...                   scopes=["notes.read"], state="s", challenge=None)
    'https://id.example/authorize?response_type=code&client_id=c&\
redirect_uri=http%3A%2F%2F127.0.0.1%3A9%2Fcb&scope=notes.read&state=s'

    An MCP server's canonical URI goes in ``resource`` (RFC 8707):

    >>> mcp = OAuthConfig("https://id.example/authorize", "https://id.example/t",
    ...                   resource="https://api.example/mcp")
    >>> authorization_url(mcp, client_id="c", redirect_uri="http://127.0.0.1:9/cb",
    ...                   scopes=[], state="s", challenge=None).endswith(
    ...     "&resource=https%3A%2F%2Fapi.example%2Fmcp")
    True
    """
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": " ".join(scopes),
        "state": state,
    }
    if challenge is not None:
        params["code_challenge"] = challenge
        params["code_challenge_method"] = "S256"
    if config.resource is not None:
        params["resource"] = config.resource
    separator = "&" if "?" in config.authorization_url else "?"
    return config.authorization_url + separator + urlencode(params)


def _post(url: str, body: bytes, content_type: str) -> dict[str, Any]:
    request = Request(
        url,
        data=body,
        headers={
            "Content-Type": content_type,
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
            raw = response.read()
    except HTTPError as exc:
        # The provider's own error code decides what happens next: an
        # invalid_grant on refresh means the user must connect again.
        error = _json_object(exc.read()) or {}
        raise OAuthError(
            str(error.get("error", f"http_{exc.code}")),
            str(error.get("error_description", "")),
        ) from exc
    if not raw.strip():
        return {}  # RFC 7009 revocation may answer with an empty body
    data = _json_object(raw)
    if data is None:
        raise OAuthError("invalid_response", f"{url} did not return a JSON object")
    return data


def _json_object(raw: bytes) -> dict[str, Any] | None:
    """A provider body as a JSON object, or ``None`` when it is not one.

    >>> _json_object(b'{"error": "invalid_grant"}')
    {'error': 'invalid_grant'}
    >>> _json_object(b"<html>502</html>"), _json_object(b"{broken")
    (None, None)
    """
    text = raw.decode("utf-8", errors="replace").strip()
    if not text.startswith("{"):
        return None
    try:
        # Provider error bodies are untrusted; one that is not JSON says
        # nothing, and the HTTP status still decides the error.
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def register_client(
    config: OAuthConfig, *, redirect_uri: str, name: str
) -> RegisteredClient:
    """Register a client (RFC 7591); the provider may also issue a secret."""
    assert config.registration_url is not None
    data = _post(
        config.registration_url,
        json.dumps(
            {
                "client_name": name,
                "redirect_uris": [redirect_uri],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            }
        ).encode("utf-8"),
        "application/json",
    )
    client_id = data.get("client_id")
    if not isinstance(client_id, str) or not client_id:
        raise OAuthError("invalid_client_metadata", "registration gave no client_id")
    secret = data.get("client_secret")
    return RegisteredClient(client_id, secret if isinstance(secret, str) else None)


def _token(data: dict[str, Any]) -> TokenResponse:
    access = data.get("access_token")
    if not isinstance(access, str) or not access:
        raise OAuthError("invalid_response", "token response has no access_token")
    refresh = data.get("refresh_token")
    scope = data.get("scope")
    return TokenResponse(
        access_token=access,
        refresh_token=refresh if isinstance(refresh, str) and refresh else None,
        expires_in=_seconds(data.get("expires_in")),
        scope=scope if isinstance(scope, str) else None,
    )


def _seconds(value: object) -> float | None:
    """``expires_in`` as seconds; some providers send it as a string.

    >>> _seconds(3600), _seconds("3600"), _seconds(None), _seconds("soon")
    (3600.0, 3600.0, None, None)
    """
    if isinstance(value, int | float) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str) and value.strip().isdigit():
        return float(value)
    return None


def exchange_code(
    config: OAuthConfig,
    *,
    client_id: str,
    code: str,
    redirect_uri: str,
    verifier: str | None,
    client_secret: str | None = None,
) -> TokenResponse:
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        **_secret(client_secret),
    }
    if verifier is not None:
        form["code_verifier"] = verifier
    if config.resource is not None:
        form["resource"] = config.resource
    return _token(
        _post(
            config.token_url,
            urlencode(form).encode("ascii"),
            "application/x-www-form-urlencoded",
        )
    )


def refresh(
    token_url: str,
    *,
    client_id: str,
    refresh_token: str,
    resource: str | None = None,
    client_secret: str | None = None,
) -> TokenResponse:
    form = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id,
        **_secret(client_secret),
    }
    if resource is not None:
        form["resource"] = resource
    return _token(
        _post(
            token_url,
            urlencode(form).encode("ascii"),
            "application/x-www-form-urlencoded",
        )
    )


def revoke(
    revocation_url: str,
    *,
    client_id: str,
    token: str,
    client_secret: str | None = None,
) -> None:
    form = {"token": token, "client_id": client_id, **_secret(client_secret)}
    _post(
        revocation_url,
        urlencode(form).encode("ascii"),
        "application/x-www-form-urlencoded",
    )


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        # Never re-send the bearer token to wherever a redirect points.
        return None


def check_bearer(url: str, token: str) -> bool:
    """Whether ``url`` accepts ``token`` as a bearer credential.

    Redirects are not followed, so the token goes only to ``url``; a redirect
    counts as not accepted.
    """
    request = Request(
        url,
        headers={"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT},
    )
    opener = build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            return 200 <= int(response.status) < 300
    except HTTPError as exc:
        if exc.code in (401, 403) or 300 <= exc.code < 400:
            return False
        raise
