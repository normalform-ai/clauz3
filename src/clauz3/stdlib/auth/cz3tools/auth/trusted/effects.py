"""The trusted ``connect`` effect: ask the user to grant a service a scope.

The service and its scopes are declared by the library that uses them, in
the ``auth`` section of its ``clauz3.yaml``. The host runs the consent flow
(the provider's consent page for OAuth, or a token page on 127.0.0.1 for a
personal access token) and keeps the token in its own credential store. The
program gets back only a status string.
"""

import deal

import clauz3
from clauz3.auth import connect_service

CONNECTED = "connected"
NOT_CONNECTED = "not_connected"
DENIED = "denied"


@clauz3.requires(
    lambda service, scope: len(service) > 0 and len(scope) > 0,
    message="service and scope must be non-empty",
)
@deal.has("network", "io", "global", "import")
@clauz3.trusted
def connect(service: str, scope: str) -> str:
    """Ask the user to grant ``service`` the named ``scope``.

    ``scope`` is a scope name declared by the service's library, such as
    ``"read"`` or ``"write"``. If the scope is already granted this returns
    ``"connected"`` without asking. Otherwise the user sees the consent page
    and this waits for them. Returns ``"connected"``, ``"not_connected"``
    (the user did not finish in time) or ``"denied"``. The access token is
    never returned.
    """
    return connect_service(service, scope)
