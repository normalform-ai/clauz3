# web_search

A trusted `clauz3` layer for web search with query-length, query-count, and
substring-based privacy / exfil guards. The backend search service is
configurable; the stdlib does not pick a vendor.

Unlike the layers under `examples/`, this effect is **real**, not a mock:
`web_search` actually POSTs the query to a JSON endpoint. The prover never
runs the body — it records each call as a fact and proves the contract.
The body runs only under `clauz3 run`, after a program is proved and approved.

## Install

```bash
clauz3 install stdlib:web_search
```

## Choosing a backend

`web_search` needs a search endpoint, which you set as the library's
**settings**: on the Libraries page of `clauz3 ui` (the web_search card shows
*Needs setup* until it is set), with `clauz3 settings set web_search <NAME>`,
or as environment variables. The environment wins over the stored value, and
the stored value over the manifest default.

| Setting | Required | Meaning |
| --- | --- | --- |
| `CLAUZ3_SEARCH_URL` | yes | The endpoint, an `http://` or `https://` URL. |
| `CLAUZ3_SEARCH_BACKEND` | no (default `adapter`) | `searxng` or `adapter`: how the endpoint is called. |
| `CLAUZ3_SEARCH_API_KEY` | no, secret | Forwarded to an adapter as `key`; never shown once saved. |

Until `CLAUZ3_SEARCH_URL` is set, the agent's `libraries` and `tools` calls
report the library as unavailable, and a call fails saying how to set it.

### A SearXNG instance you run

[SearXNG](https://docs.searxng.org/) is a self-hostable metasearch engine
with a JSON [search API](https://docs.searxng.org/dev/search_api.html). JSON
output is off by default: add `json` to `search.formats` in its
`settings.yml` (keep `html`) and restart it. Then set:

```bash
clauz3 settings set web_search CLAUZ3_SEARCH_URL      # http://localhost:8888/search
clauz3 settings set web_search CLAUZ3_SEARCH_BACKEND  # searxng
```

The library sends `GET <url>?q=<query>&format=json` and returns each result's
`url`. Most public instances disable JSON output; use one you run.

### A hosted search API through an adapter

With `CLAUZ3_SEARCH_BACKEND` left at `adapter`, the library POSTs
`{"query": str, "key": str}` as JSON to `CLAUZ3_SEARCH_URL` and expects a JSON
array of result URL strings back. `key` is `CLAUZ3_SEARCH_API_KEY`, or empty.
A hosted API such as the [Brave Search API](https://brave.com/search/api/)
needs a few lines of glue to speak this, for example:

```python
# adapter.py: serve with `uv run --with fastapi --with uvicorn --with httpx uvicorn adapter:app`
import httpx
from fastapi import FastAPI

app = FastAPI()


@app.post("/")
def search(body: dict[str, str]) -> list[str]:
    response = httpx.get(
        "https://api.search.brave.com/res/v1/web/search",
        params={"q": body["query"]},
        headers={"X-Subscription-Token": body["key"]},
    )
    response.raise_for_status()
    return [result["url"] for result in response.json()["web"]["results"]]
```

Set `CLAUZ3_SEARCH_URL` to `http://127.0.0.1:8000/` and
`CLAUZ3_SEARCH_API_KEY` to your Brave key (secret input is read from a prompt
or stdin, never the command line).

The test cases (which exercise only the prover, not the body) work without
any backend configured.

## Effects

Import with `from cz3tools.web_search.trusted.effects import web_search`:

- `web_search(query: str) -> list[str]` — return a list of result URLs.
  Precondition: `query` is non-empty.

## Contracts

Import with `from cz3tools.web_search.trusted import contracts as srch`:

- `srch.no_guarantees()` — explicit null contract.
- `srch.no_searches()` — the program issues no searches.
- `srch.searches_at_most(count)` — at most `count` searches occur.
- `srch.query_length_at_most(max_chars)` — every query is at most
  `max_chars` long.
- `srch.no_query_contains(substring)` — no query contains `substring`
  (privacy / exfil guard).

## Example

```python
import clauz3
from cz3tools.web_search.trusted import contracts as srch
from cz3tools.web_search.trusted.effects import web_search


@clauz3.guarantee(srch.searches_at_most(3))
@clauz3.guarantee(srch.query_length_at_most(100))
@clauz3.guarantee(srch.no_query_contains("BEGIN PRIVATE KEY"))
def main() -> None:
    web_search("clauz3 static contracts")
```

## Tests

```bash
clauz3 test stdlib:web_search
```

`tests/cases/*_pass.py` must prove; `tests/cases/*_fail.py` must not.

The test suite is proof-only — it never hits the configured backend and
does not require `CLAUZ3_SEARCH_URL` to be set.
