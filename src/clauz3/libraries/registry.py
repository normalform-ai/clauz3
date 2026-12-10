"""The shared library registry: sources, pinned refs and accreditation records.

The registry lives in normalform-ai/clauz3-registry as one ``registry.yaml``.
Each entry pins a ref of a ``gh:`` source and carries the record CI wrote
when it accredited that ref: the library's own proof cases and tests passed
(or not) against a stated clauz3. Descriptions stay in each library's
manifests, never in the registry.

Reading it fetches one YAML file over HTTPS (with a short timeout) and never
clones or executes library code. A fetched copy is cached under the
user-wide store for :data:`MAX_AGE` seconds. When the registry cannot be
fetched (offline, or a private repository without a token), the cached copy
is used, and failing that the caller falls back to the built-in
``library_registry.yaml``.

``CLAUZ3_REGISTRY_URL`` overrides the URL (an ``https://`` or ``file://`` URL
or a local path); ``CLAUZ3_REGISTRY_URL=off`` disables the registry.
"""

import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from clauz3.libraries.manifest import ManifestError, load_yaml

#: The registry's git ref that this clauz3 reads.
REGISTRY_REF = "main"
REGISTRY_URL = (
    "https://raw.githubusercontent.com/normalform-ai/clauz3-registry/"
    f"{REGISTRY_REF}/registry.yaml"
)
#: Seconds a fetched copy is reused before fetching again.
MAX_AGE = 3600
TIMEOUT = 3.0


@dataclass(frozen=True)
class RegistryEntry:
    source: str
    ref: str
    visibility: str
    accreditation: str


def accreditation_summary(record: dict[str, Any] | None) -> str:
    """One line describing an accreditation record.

    >>> accreditation_summary({"status": "accredited", "clauz3": "0.3.1",
    ...                        "date": "2026-12-09"})
    'accredited against clauz3 0.3.1 on 2026-12-09'
    >>> accreditation_summary({"status": "failed", "clauz3": "0.3.1",
    ...                        "date": "2026-12-09"})
    'failed accreditation against clauz3 0.3.1 on 2026-12-09'
    >>> accreditation_summary({"status": "credentials-required",
    ...                        "clauz3": "0.3.1", "date": "2026-12-09"})
    'not accredited: its tests need credentials (2026-12-09)'
    >>> accreditation_summary(None)
    'not yet accredited'
    """
    if not record:
        return "not yet accredited"
    status, version, date = record["status"], record["clauz3"], record["date"]
    if status == "accredited":
        return f"accredited against clauz3 {version} on {date}"
    if status == "failed":
        return f"failed accreditation against clauz3 {version} on {date}"
    return f"not accredited: its tests need credentials ({date})"


def parse_registry(text: str, label: str) -> list[RegistryEntry]:
    """Entries of a registry document.

    >>> parse_registry('''
    ... schema_version: 1
    ... libraries:
    ... - name: x
    ...   source: gh:org/x
    ...   ref: v1
    ...   visibility: public
    ...   clauz3: 0.3.1
    ... ''', "example")[0].accreditation
    'not yet accredited'
    """
    data = load_yaml(text, label)
    libraries = data.get("libraries")
    if data.get("schema_version") != 1 or not isinstance(libraries, list):
        raise ManifestError(f"{label}: expected schema_version 1 and a libraries list")
    entries = []
    for library in libraries:
        if not isinstance(library, dict) or not all(
            isinstance(library.get(key), str) for key in ("source", "ref", "visibility")
        ):
            raise ManifestError(f"{label}: each entry needs source, ref and visibility")
        if not library["source"].startswith("gh:"):
            raise ManifestError(f"{label}: registry sources must be gh:org/repo")
        record = library.get("accreditation")
        if record is not None and not isinstance(record, dict):
            raise ManifestError(f"{label}: accreditation must be a mapping")
        entries.append(
            RegistryEntry(
                source=library["source"],
                ref=library["ref"],
                visibility=library["visibility"],
                accreditation=accreditation_summary(record),
            )
        )
    return entries


def registry_url() -> str | None:
    """The configured registry URL, or ``None`` when it is disabled."""
    url = os.environ.get("CLAUZ3_REGISTRY_URL", REGISTRY_URL)
    return None if url in {"", "off"} else url


def _download(url: str) -> str | None:
    """The registry text at an https URL, or ``None`` when it cannot be fetched."""
    request = urllib.request.Request(url)  # noqa: S310 - the scheme is checked
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token and urlparse(url).hostname == "raw.githubusercontent.com":
        request.add_header("Authorization", f"token {token}")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310
            return str(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        # Offline, not found, or private without a token: use the fallback.
        return None


def registry_entries(cache_dir: Path) -> list[RegistryEntry] | None:
    """The registry's entries, or ``None`` when it is disabled or unavailable.

    A local registry (a path or ``file://`` URL) is read directly. A fetched
    one is cached in ``cache_dir``, keyed by its URL.
    """
    url = registry_url()
    if url is None:
        return None
    parsed = urlparse(url)
    if parsed.scheme in {"", "file"}:
        path = Path(parsed.path if parsed.scheme else url)
        return parse_registry(path.read_text(), str(path)) if path.is_file() else None
    if parsed.scheme != "https":
        raise ManifestError(f"CLAUZ3_REGISTRY_URL must be https, file or a path: {url}")
    cache = cache_dir / f"registry-{sha256(url.encode()).hexdigest()[:16]}.yaml"
    if cache.is_file() and time.time() - cache.stat().st_mtime < MAX_AGE:
        return parse_registry(cache.read_text(), str(cache))
    text = _download(url)
    if text is None:
        return (
            parse_registry(cache.read_text(), str(cache)) if cache.is_file() else None
        )
    entries = parse_registry(text, url)
    cache_dir.mkdir(parents=True, exist_ok=True)
    temporary = cache.with_suffix(f".{uuid4().hex}.tmp")
    temporary.write_text(text)
    temporary.replace(cache)
    return entries
