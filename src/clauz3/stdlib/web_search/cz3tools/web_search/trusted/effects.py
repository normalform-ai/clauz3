"""Trusted web-search effect: a real (non-mock) search via a configurable backend.

The stdlib deliberately does not pick a search vendor. The body reads its
backend from the settings this library declares in ``clauz3.yaml``:

- ``CLAUZ3_SEARCH_URL`` (required): the endpoint.
- ``CLAUZ3_SEARCH_BACKEND``: ``searxng`` sends ``GET <url>?q=<query>&format=json``
  to a SearXNG instance and reads each result's ``url``; ``adapter`` (the
  default) POSTs ``{"query": ..., "key": ...}`` as JSON and expects a JSON
  array of URL strings back.
- ``CLAUZ3_SEARCH_API_KEY`` (secret, optional): forwarded as ``key`` to an
  adapter.

Each resolves from the environment, then the host's store (the Libraries page
or ``clauz3 settings set web_search <NAME>``), then the manifest default. They
are read inside the body, at call time, never at import, so no value is
visible to agent programs.

This keeps the contract layer — which is the durable part of stdlib — vendor-
independent. The agent's guarantees about query length, query count, and
banned query substrings hold no matter which search service is on the other
end of the wire. Proof never executes the body, so unset settings during
testing are fine.
"""

import json
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

import deal

import clauz3
from clauz3.settings import get_setting, require_setting

DEFAULT_USER_AGENT = "clauz3-web-search/0.1"
DEFAULT_TIMEOUT_SECONDS = 30
HEADERS = {"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json"}
SEARXNG_HELP = (
    "SearXNG at CLAUZ3_SEARCH_URL did not return JSON results. Enable JSON "
    "output by adding json to search.formats in its settings.yml, and point "
    "CLAUZ3_SEARCH_URL at its /search URL. See "
    "https://normalform-ai.github.io/clauz3/stdlib/web_search/#choosing-a-backend"
)


def _searxng(endpoint: str, query: str) -> list[str]:
    """``GET <endpoint>?q=<query>&format=json``; each result's ``url``."""
    parts = urlsplit(endpoint)
    params = urlencode({"q": query, "format": "json"})
    url = urlunsplit(
        parts._replace(query="&".join(filter(None, [parts.query, params])))
    )
    try:
        response = urlopen(
            Request(url, headers=HEADERS), timeout=DEFAULT_TIMEOUT_SECONDS
        )  # noqa: S310
    except HTTPError as exc:
        # SearXNG answers 403 when the json format is not enabled.
        if exc.code == 403:
            raise RuntimeError(f"{SEARXNG_HELP} (HTTP 403)") from exc
        raise
    with response:
        if response.headers.get_content_type() != "application/json":
            raise RuntimeError(SEARXNG_HELP)
        parsed = json.load(response)
    results = parsed.get("results") if isinstance(parsed, dict) else None
    if not isinstance(results, list):
        raise RuntimeError(SEARXNG_HELP)
    return [
        result["url"]
        for result in results
        if isinstance(result, dict) and isinstance(result.get("url"), str)
    ]


def _adapter(endpoint: str, query: str, api_key: str) -> list[str]:
    """POST ``{"query", "key"}`` as JSON; expect a JSON array of URL strings."""
    request = Request(
        endpoint,
        data=json.dumps({"query": query, "key": api_key}).encode("utf-8"),
        headers={**HEADERS, "Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=DEFAULT_TIMEOUT_SECONDS) as response:  # noqa: S310
        parsed = json.loads(response.read().decode("utf-8", errors="replace"))
    if not isinstance(parsed, list):
        raise RuntimeError(
            "the search adapter at CLAUZ3_SEARCH_URL must return a JSON array of "
            "URL strings; for a SearXNG instance set CLAUZ3_SEARCH_BACKEND=searxng"
        )
    return [str(url) for url in parsed]


@clauz3.requires(lambda query: len(query) > 0, message="query must be non-empty")
@deal.has("network", "io", "global", "import")
@clauz3.trusted
def web_search(query: str) -> list[str]:
    """Search for ``query`` and return a list of result URLs as strings.

    The backend is configured by the library's settings (``CLAUZ3_SEARCH_URL``,
    ``CLAUZ3_SEARCH_BACKEND``, ``CLAUZ3_SEARCH_API_KEY``). If the user has not
    set ``CLAUZ3_SEARCH_URL``, the call fails saying how to set it.
    """
    endpoint = require_setting(__file__, "CLAUZ3_SEARCH_URL")
    if get_setting(__file__, "CLAUZ3_SEARCH_BACKEND") == "searxng":
        return _searxng(endpoint, query)
    return _adapter(
        endpoint, query, get_setting(__file__, "CLAUZ3_SEARCH_API_KEY") or ""
    )
