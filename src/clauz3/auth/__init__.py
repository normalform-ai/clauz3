"""Host-owned service auth for trusted library code.

A library declares its auth in its manifest (``auth:`` in
``cz3tools/<domain>/clauz3.yaml``). The user grants a scope through the
trusted ``connect`` effect (``stdlib:auth``) or the Libraries page. Trusted
effect bodies then ask the host for a token at call time::

    from clauz3.auth import access_token

    @clauz3.trusted
    def list_notes() -> list[str]:
        token = access_token("notes", effect="list_notes")
        ...

:func:`access_token` checks the scope that the manifest's ``auth.effects``
assigns to the effect, refreshes an expired OAuth token, and raises
:class:`NotConnectedError` (``not connected (read)``) when the scope is not
granted. Call it inside the effect body, never at module level, and never
return the token: whatever an effect returns reaches the program.

Untrusted programs cannot import ``clauz3.auth``; see
``docs/explanation/auth-security.md``.
"""

from clauz3.auth.host import (
    ConnectStatus,
    NotConnectedError,
    access_token,
    connect_service,
)
from clauz3.auth.spec import AuthError

__all__ = [
    "AuthError",
    "ConnectStatus",
    "NotConnectedError",
    "access_token",
    "connect_service",
]
