"""Notes effects that get their token from the host at call time.

``access_token("notes", effect=...)`` checks the scope this library's
manifest assigns to the effect (``auth.effects``), refreshes an expired
token, and raises ``NotConnectedError`` (``not connected (read)``) if the
user has not granted it. The token is used for the request and never
returned to the program.
"""

import json
from urllib.request import Request, urlopen

import deal

import clauz3
from clauz3.auth import access_token

#: The API the token is sent to. A fixed constant, reviewed with the
#: library: never take a token's destination from the environment or from
#: anything the program controls.
API_URL = "http://127.0.0.1:8719"


def _request(path: str, token: str, body: bytes | None = None) -> bytes:
    request = Request(
        API_URL + path,
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST" if body is not None else "GET",
    )
    with urlopen(request, timeout=30) as response:  # noqa: S310
        return bytes(response.read())


@deal.has("network", "io", "global", "import")
@clauz3.trusted
def list_notes() -> list[str]:
    """Return every note. Needs the ``read`` scope."""
    token = access_token("notes", effect="list_notes")
    return [str(note) for note in json.loads(_request("/notes", token))["notes"]]


@clauz3.requires(lambda text: len(text) > 0, message="text must be non-empty")
@deal.has("network", "io", "global", "import")
@clauz3.trusted
def add_note(text: str) -> None:
    """Add a note. Needs the ``write`` scope."""
    token = access_token("notes", effect="add_note")
    _request("/notes", token, json.dumps({"text": text}).encode("utf-8"))
