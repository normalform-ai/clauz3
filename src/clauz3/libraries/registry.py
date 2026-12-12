"""The shared library registry: sources, pinned refs and accreditation records.

The registry lives in normalform-ai/clauz3-registry as one ``registry.yaml``.
Each entry pins a ref of a ``gh:`` source and carries the record CI wrote
when it accredited that ref: the library's own proof cases and tests passed
(or not) against a stated clauz3. Descriptions stay in each library's
manifests, never in the registry.

Reading it fetches one YAML file over HTTPS (each network step bounded by
:data:`TIMEOUT`, no new step or read started after :data:`DEADLINE`, one retry
after a network failure, and a size cap) and never clones or executes library
code. A fetched copy is cached under the user-wide store for
:data:`MAX_AGE` seconds, and a failed fetch is not retried for
:data:`RETRY_AFTER` seconds. When the registry cannot be fetched (offline, or
not reachable) or is malformed, the last good cached copy is used, and failing
that the caller falls back to the built-in ``library_registry.yaml``; a
malformed registry also warns.

A copy older than :data:`MAX_AGE` is never presented as current: each of its
accreditation lines says how old the copy is, and whether refreshing it
failed. Accreditation is only displayed; nothing is installed or trusted on
its strength. Readers that never wait on the network (the UI) start
:func:`refresh_in_background`, so the label clears once a refresh succeeds.

``CLAUZ3_REGISTRY_URL`` overrides the URL (an ``https://`` or ``file://`` URL
or a local path, which must exist); ``CLAUZ3_REGISTRY_URL=off`` disables the
registry.
"""

import datetime
import http.client
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.request
import warnings
from collections.abc import Callable
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from clauz3.libraries.manifest import MAX_METADATA_BYTES, ManifestError, load_yaml

#: The registry's git ref that this clauz3 reads.
REGISTRY_REF = "main"
REGISTRY_URL = (
    "https://raw.githubusercontent.com/normalform-ai/clauz3-registry/"
    f"{REGISTRY_REF}/registry.yaml"
)
#: Seconds a fetched copy is reused before fetching again.
MAX_AGE = 3600
#: Seconds after a failed fetch before trying the network again.
RETRY_AFTER = 300
#: Seconds each socket operation (connect, TLS handshake, read) may take. A
#: busy laptop can need several seconds for a handshake that is instant idle.
TIMEOUT = 10.0
#: Seconds after which no new try, connection or read starts. A step already
#: under way may still run for up to TIMEOUT.
DEADLINE = 20.0
#: Tries per fetch: a network failure (not an HTTP error) is retried once.
ATTEMPTS = 2

_SOURCE = re.compile(r"gh:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_REF = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9_./-]*")
_STATUSES = {"accredited", "failed", "credentials-required"}


class RegistryWarning(UserWarning):
    """The shared registry is malformed; the fallback is used instead."""


@dataclass(frozen=True)
class RegistryEntry:
    source: str
    ref: str
    accreditation: str


def accreditation_summary(record: dict[str, Any] | None) -> str:
    """One line describing a validated accreditation record.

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


def _record(value: object, label: str) -> dict[str, Any] | None:
    """Validate the fields of an accreditation record that clauz3 displays."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ManifestError(f"{label}: accreditation must be a mapping")
    status = value.get("status")
    if not isinstance(status, str) or status not in _STATUSES:
        raise ManifestError(f"{label}: unknown accreditation status")
    record = dict(value)
    for key in ("clauz3", "date"):
        field = record.get(key)
        # Unquoted YAML reads 2026-12-09 as a date; that is lossless. A version
        # is never coerced (0.10 would read as 0.1), so it must be quoted.
        if key == "date" and isinstance(field, datetime.datetime):
            field = field.date().isoformat()
        elif key == "date" and isinstance(field, datetime.date):
            field = field.isoformat()
        if not isinstance(field, str) or not _REF.fullmatch(field):
            raise ManifestError(f"{label}: accreditation {key} must be a plain string")
        record[key] = field
    return record


def parse_registry(text: str, label: str) -> list[RegistryEntry]:
    """Entries of a registry document; anything malformed is a ManifestError.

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
        if not isinstance(library, dict):
            raise ManifestError(f"{label}: each entry must be a mapping")
        source, ref = library.get("source"), library.get("ref")
        if not isinstance(source, str) or not _SOURCE.fullmatch(source):
            raise ManifestError(f"{label}: each source must be gh:org/repo")
        if not isinstance(ref, str) or not _REF.fullmatch(ref):
            raise ManifestError(f"{label}: {source}: ref must be a tag, branch or sha")
        record = _record(library.get("accreditation"), f"{label}: {source}")
        entries.append(RegistryEntry(source, ref, accreditation_summary(record)))
    sources = [entry.source for entry in entries]
    if len(set(sources)) != len(sources):
        raise ManifestError(f"{label}: duplicate sources")
    return entries


def registry_url() -> str | None:
    """The configured registry URL, or ``None`` when it is disabled."""
    url = os.environ.get("CLAUZ3_REGISTRY_URL", REGISTRY_URL)
    return None if url in {"", "off"} else url


def _local_path(url: str) -> Path | None:
    """The file a local registry URL names, or ``None`` for a remote URL.

    >>> _local_path("file:///tmp/my%20registry.yaml").as_posix()
    '/tmp/my registry.yaml'
    >>> _local_path("file:///tmp/a%2520b.yaml").as_posix()
    '/tmp/a%20b.yaml'
    >>> _local_path("https://example.com/registry.yaml") is None
    True
    >>> _local_path("file://server/share/registry.yaml")  # doctest: +ELLIPSIS
    Traceback (most recent call last):
    ...
    clauz3.libraries.manifest.ManifestError: CLAUZ3_REGISTRY_URL must name a local ...
    """
    parsed = urlparse(url)
    if parsed.scheme == "file":
        # file:////server/share has an empty netloc but is a UNC path too.
        if parsed.netloc not in {"", "localhost"} or parsed.path.startswith("//"):
            # A host or UNC share would silently become a local path.
            raise ManifestError(f"CLAUZ3_REGISTRY_URL must name a local file: {url}")
        return Path(urllib.request.url2pathname(parsed.path))
    # A Windows drive letter parses as a one-letter scheme.
    if parsed.scheme == "" or len(parsed.scheme) == 1:
        return Path(url)
    return None


class _HttpsRedirectsOnly(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only to another https URL, never a downgrade."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        if urlparse(newurl).scheme != "https":
            return None  # urllib then raises HTTPError, an OSError
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _read_until(response: Any, deadline: float) -> bytes | None:
    """Read at most ``MAX_METADATA_BYTES + 1`` bytes, or ``None`` past ``deadline``.

    ``read1`` returns what has arrived, so a server trickling bytes cannot
    hold the listing beyond the deadline.
    """
    chunks: list[bytes] = []
    size = 0
    while size <= MAX_METADATA_BYTES:
        if time.monotonic() > deadline:
            return None
        chunk: bytes = response.read1(MAX_METADATA_BYTES + 1 - size)
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
    return b"".join(chunks)


def _fetch(url: str, deadline: float) -> bytes | None:
    """One try at the body of ``url``; ``None`` for an answer not worth retrying.

    Network failures (offline, timeouts, a dropped connection) raise, so the
    caller may try again; an HTTP error or a refused redirect is an answer.
    """
    opener = urllib.request.build_opener(_HttpsRedirectsOnly)
    timeout = max(0.1, min(TIMEOUT, deadline - time.monotonic()))
    try:
        with opener.open(url, timeout=timeout) as response:
            if urlparse(response.url).scheme != urlparse(url).scheme:
                return None
            return _read_until(response, deadline)
    except urllib.error.HTTPError:
        # Not found, or a refused redirect (urllib raises HTTPError for it).
        return None
    except urllib.error.URLError as exc:
        # A certificate that fails verification will fail again.
        if isinstance(exc.reason, ssl.SSLCertVerificationError):
            return None
        raise


def _download(url: str) -> str | None:
    """The registry text at ``url``, or ``None`` when it cannot be fetched.

    The registry repository is public, so the request carries no credentials.
    A redirect away from https counts as a failure. A network failure is
    retried once while :data:`DEADLINE` allows.
    """
    deadline = time.monotonic() + DEADLINE
    body = None
    for _ in range(ATTEMPTS):
        try:
            body = _fetch(url, deadline)
            break
        except (OSError, http.client.HTTPException):
            # Offline, a timeout, or a broken response (URLError and timeouts
            # are OSErrors): retry while time is left, then use the fallback.
            if time.monotonic() >= deadline:
                break
    if body is None:
        return None
    # Checked before decoding, so a cut inside a multi-byte character reads as
    # "too large" like any other oversized body, not as a network failure.
    if len(body) > MAX_METADATA_BYTES:
        warnings.warn(
            f"ignoring the shared registry: {url} is larger than "
            f"{MAX_METADATA_BYTES} bytes (too large)",
            RegistryWarning,
            2,
        )
        return None
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        warnings.warn(
            f"ignoring the shared registry: {url} is not UTF-8", RegistryWarning, 2
        )
        return None


def _parsed_or_none(text: str, label: str) -> list[RegistryEntry] | None:
    """Parse a fetched or cached registry; a malformed one warns and is ignored."""
    try:
        return parse_registry(text, label)
    except ManifestError as exc:
        warnings.warn(f"ignoring the shared registry: {exc}", RegistryWarning, 2)
        return None


def _age(seconds: float) -> str:
    """A rough, readable age.

    >>> _age(30), _age(150), _age(3 * 3600 + 5), _age(86400), _age(5 * 86400)
    ('less than a minute', '2 minutes', '3 hours', '1 day', '5 days')
    """
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= size:
            count = int(seconds // size)
            return f"{count} {unit}{'' if count == 1 else 's'}"
    return "less than a minute"


def stale_note(age: float, *, refresh_failed: bool) -> str:
    """What a cached copy ``age`` seconds old adds to each accreditation line.

    >>> stale_note(19 * 3600, refresh_failed=True).split(", so")[0]
    'from a cached registry copy 19 hours old; refreshing it failed'
    >>> stale_note(2 * 86400, refresh_failed=False)
    'from a cached registry copy 2 days old, so this may be out of date'
    """
    reason = "; refreshing it failed" if refresh_failed else ""
    return (
        f"from a cached registry copy {_age(age)} old{reason}, "
        "so this may be out of date"
    )


def _cache_files(cache_dir: Path, url: str) -> tuple[Path, Path]:
    """The cached copy of the registry at ``url`` and its failed-fetch marker."""
    key = sha256(url.encode()).hexdigest()[:16]
    return cache_dir / f"registry-{key}.yaml", cache_dir / f"registry-{key}.failed"


def _mtime(path: Path) -> float | None:
    """When ``path`` was last written, or ``None`` if it does not exist.

    A background refresh may remove the failed marker at any moment.
    """
    try:
        return path.stat().st_mtime
    except FileNotFoundError:
        return None


def _younger_than(path: Path, seconds: float) -> bool:
    written = _mtime(path)
    return written is not None and time.time() - written < seconds


def registry_entries(
    cache_dir: Path, *, fetch: bool = False
) -> list[RegistryEntry] | None:
    """The registry's entries, or ``None`` when it is disabled or unavailable.

    A local registry (a path or ``file://`` URL) is read directly and must
    exist and be valid. A remote one is cached in ``cache_dir``, keyed by its
    URL. Only with ``fetch`` may this touch the network, and then only when the
    cache is older than :data:`MAX_AGE`; a malformed fetch is never cached and
    falls back with a warning. Without ``fetch`` it reads the cached copy, at
    any age, so install, setup and the UI never wait on the network.

    A cached copy older than :data:`MAX_AGE` is served with
    :func:`stale_note` appended to each accreditation, so stale accreditation
    is never shown as current.
    """
    url = registry_url()
    if url is None:
        return None
    path = _local_path(url)
    if path is not None:
        if not path.is_file():
            raise ManifestError(f"CLAUZ3_REGISTRY_URL names no file: {path}")
        return parse_registry(path.read_text(encoding="utf-8"), str(path))
    if urlparse(url).scheme != "https":
        raise ManifestError(f"CLAUZ3_REGISTRY_URL must be https, file or a path: {url}")
    cache, failed = _cache_files(cache_dir, url)
    now = time.time()

    def cached(*, refresh_failed: bool = False) -> list[RegistryEntry] | None:
        # The cache is always UTF-8, whatever the locale (cp1252 on Windows).
        if not cache.is_file():
            return None
        written = cache.stat().st_mtime
        try:
            text = cache.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            warnings.warn(
                f"ignoring the shared registry: {cache} is not UTF-8",
                RegistryWarning,
                2,
            )
            return None
        entries = _parsed_or_none(text, str(cache))
        age = time.time() - written
        if entries is None or age < MAX_AGE:
            return entries
        # The marker may be unwritable (a read-only store), so a fetch that
        # just failed says so itself.
        refresh_failed = refresh_failed or ((_mtime(failed) or 0.0) >= written)
        note = stale_note(age, refresh_failed=refresh_failed)
        return [
            replace(entry, accreditation=f"{entry.accreditation} ({note})")
            for entry in entries
        ]

    if not fetch:
        return cached()
    # A fresh but unparseable copy (say, after an upgrade tightened
    # validation) counts as absent, so a valid remote copy is fetched.
    fresh = cache.is_file() and now - cache.stat().st_mtime < MAX_AGE
    if fresh and (entries := cached()) is not None:
        return entries
    if failed.is_file() and now - failed.stat().st_mtime < RETRY_AFTER:
        return cached()
    text = _download(url)
    entries = None if text is None else _parsed_or_none(text, url)
    if text is None or entries is None:
        _write_cache(cache_dir, failed.touch)
        return cached(refresh_failed=True)

    def store() -> None:
        failed.unlink(missing_ok=True)
        temporary = cache.with_suffix(f".{uuid4().hex}.tmp")
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(cache)

    _write_cache(cache_dir, store)
    return entries


_REFRESHING = threading.Lock()
#: When this process last started a background refresh (time.monotonic), so
#: a store where the failed marker cannot be written still waits RETRY_AFTER.
_LAST_REFRESH: float | None = None


def refresh_in_background(cache_dir: Path) -> threading.Thread | None:
    """Refresh a stale remote copy on a daemon thread; the caller never waits.

    It fetches only when :func:`registry_entries` would (the copy is older than
    :data:`MAX_AGE` and no fetch failed in the last :data:`RETRY_AFTER`
    seconds, by its marker or, should the marker be unwritable, by this
    process's own record). Returns the thread, or ``None`` when there is
    nothing to do.
    """
    global _LAST_REFRESH
    url = registry_url()
    if url is None or urlparse(url).scheme != "https":
        return None
    cache, failed = _cache_files(cache_dir, url)
    if _younger_than(cache, MAX_AGE) or _younger_than(failed, RETRY_AFTER):
        return None  # Nothing to fetch yet; spare the thread.
    if _LAST_REFRESH is not None and time.monotonic() - _LAST_REFRESH < RETRY_AFTER:
        return None
    if not _REFRESHING.acquire(blocking=False):
        return None

    def refresh() -> None:
        try:
            registry_entries(cache_dir, fetch=True)
        finally:
            _REFRESHING.release()

    thread = threading.Thread(target=refresh, name="registry-refresh", daemon=True)
    try:
        thread.start()
    except RuntimeError:
        # No thread to release the lock (an exhausted host): release it here,
        # so a later look can try again.
        _REFRESHING.release()
        return None
    _LAST_REFRESH = time.monotonic()
    return thread


def _write_cache(cache_dir: Path, write: Callable[[], None]) -> None:
    """Update the cache if the user store is writable.

    The cache only saves fetches: a read-only store (a container, a sandbox)
    must not stop listing or a project install, so it is skipped silently.
    """
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        write()
    except OSError:
        return
