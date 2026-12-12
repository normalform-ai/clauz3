"""User-owned credential store for trusted tool libraries.

Credentials are stored outside project repositories in ``credentials.json``
under the Clauz3 user data directory (``$CLAUZ3_HOME`` or
``$XDG_DATA_HOME/clauz3``, mode ``0600``). Trusted library modules read
credentials at runtime via :func:`get_credential` or :func:`require_credential`
without requiring secrets to be exported into the process environment of every
agent subprocess.

Untrusted agent programs cannot import this module or call its functions:
``clauz3.credentials`` is excluded from :data:`clauz3.interp.interpreter.CLAUZ3_SURFACE`
and has no symbolic or interpreter provider.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import NotRequired, TypedDict
from uuid import uuid4

from clauz3.libraries.discovery import global_library_root

CREDENTIALS_FILE = "credentials.json"
CREDENTIAL_NAME_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")
MAX_CREDENTIALS_BYTES = 128_000
MAX_CREDENTIAL_VALUE_BYTES = 16_000


class CredentialError(ValueError):
    """Invalid credential name, value, or storage file."""


class CredentialStatus(TypedDict):
    """Non-secret metadata safe for CLI listings and browser UI."""

    configured: bool
    source: str  # "environment", "store", "none", or "error"
    error: NotRequired[str]  # why the store could not be read


def validate_credential_name(name: str) -> str:
    """Require an uppercase identifier such as ``SLACK_BOT_TOKEN``."""
    if not isinstance(name, str) or not CREDENTIAL_NAME_PATTERN.fullmatch(name):
        raise CredentialError(
            f"invalid credential name {name!r}: expected uppercase letters, "
            "digits, and underscores (for example SLACK_BOT_TOKEN)"
        )
    return name


def credentials_path() -> Path:
    """Path to the user-wide credential store file."""
    return global_library_root() / CREDENTIALS_FILE


def _ensure_not_symlink(path: Path) -> None:
    """Refuse symlinks between the data directory and the store file.

    The data directory itself may be a symlink (a dotfiles checkout, say),
    as it may be when named by ``CLAUZ3_HOME``, which is resolved.
    """
    root = global_library_root()
    for candidate in (path, *path.parents):
        if candidate == root:
            break
        if candidate.is_symlink():
            raise CredentialError(
                f"refusing to use symbolic link for credentials: {candidate}"
            )


def _read_store() -> dict[str, str]:
    return _read_document()[0]


def _read_document() -> tuple[dict[str, str], set[str]]:
    """Stored values, and the names saved as non-secret settings.

    Only those names' values may be displayed; everything else stored here,
    including anything saved with ``clauz3 credentials set``, is a secret.
    """
    path = credentials_path()
    try:
        _ensure_not_symlink(path)
        if not path.exists():
            return {}, set()
        if not path.is_file():
            raise CredentialError(f"credential store is not a regular file: {path}")
        if path.stat().st_size > MAX_CREDENTIALS_BYTES:
            raise CredentialError(f"credential store is too large: {path}")
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        if isinstance(exc, CredentialError):
            raise
        raise CredentialError(f"cannot read credential store {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise CredentialError(f"credential store {path} must be a JSON object")
    entries = raw.get("credentials", raw)
    if not isinstance(entries, dict):
        raise CredentialError(f"credential store {path} has invalid credentials field")
    result: dict[str, str] = {}
    for key, value in entries.items():
        if not CREDENTIAL_NAME_PATTERN.fullmatch(str(key)):
            raise CredentialError(f"credential store {path} has invalid name {key!r}")
        if not isinstance(value, str) or not value.strip():
            raise CredentialError(
                f"credential {key!r} in {path} must be a non-empty string"
            )
        result[str(key)] = value
    displayable = raw.get("displayable", []) if "credentials" in raw else []
    if not isinstance(displayable, list) or not all(
        isinstance(name, str) for name in displayable
    ):
        raise CredentialError(f"credential store {path} has invalid displayable field")
    return result, set(displayable) & result.keys()


def stored_credentials() -> tuple[dict[str, str], set[str]]:
    """Every stored value by name, and the names whose values may be shown.

    For host-side code that resolves settings. Raises
    :class:`CredentialError` if the store cannot be read.
    """
    return _read_document()


def _write_store(entries: dict[str, str], displayable: set[str]) -> Path:
    path = credentials_path()
    _ensure_not_symlink(path)
    parent = path.parent
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = (
        json.dumps(
            {
                "version": 1,
                "credentials": dict(sorted(entries.items())),
                **(
                    {"displayable": sorted(displayable & entries.keys())}
                    if displayable & entries.keys()
                    else {}
                ),
            },
            indent=2,
        )
        + "\n"
    )
    if len(payload.encode("utf-8")) > MAX_CREDENTIALS_BYTES:
        raise CredentialError(
            f"credential store would exceed {MAX_CREDENTIALS_BYTES} bytes; "
            "remove unused credentials first"
        )
    temporary = path.with_suffix(f".{uuid4().hex}.tmp")
    fd = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL,
        0o600,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        temporary.chmod(0o600)
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return path


def get_credential(name: str, *, env_fallback: bool = True) -> str | None:
    """Return the secret value for ``name``, or ``None`` if unconfigured.

    Checks ``os.environ`` first when ``env_fallback`` is true, then the
    Clauz3 credential store. Whitespace is stripped.
    """
    validate_credential_name(name)
    if env_fallback:
        env_val = os.environ.get(name, "").strip()
        if env_val:
            return env_val
    stored = _read_store().get(name, "").strip()
    return stored or None


def require_credential(name: str, *, hint: str = "") -> str:
    """Return the secret value for ``name`` or raise :class:`CredentialError`."""
    value = get_credential(name)
    if value:
        return value
    extra = f" ({hint})" if hint else ""
    raise CredentialError(
        f"Credential {name} is not configured{extra}. "
        f"Run `clauz3 credentials set {name}` or configure it on the Libraries page."
    )


def set_credential(name: str, value: str, *, displayable: bool = False) -> Path:
    """Save ``name`` in the user-wide credential store with ``0600`` permissions.

    ``displayable`` marks a non-secret setting's value, which the Libraries
    page and ``clauz3 settings list`` may show; any other value is a secret.
    """
    validate_credential_name(name)
    if not isinstance(value, str):
        raise CredentialError("credential value must be a string")
    cleaned = value.strip()
    if not cleaned:
        raise CredentialError(f"credential {name} value must not be empty")
    if "\n" in cleaned or "\r" in cleaned or "\0" in cleaned:
        raise CredentialError(f"credential {name} must be a single-line value")
    if len(cleaned.encode("utf-8")) > MAX_CREDENTIAL_VALUE_BYTES:
        raise CredentialError(
            f"credential {name} is longer than {MAX_CREDENTIAL_VALUE_BYTES} bytes"
        )
    entries, shown = _read_document()
    entries[name] = cleaned
    if displayable:
        shown.add(name)
    else:
        shown.discard(name)
    return _write_store(entries, shown)


def delete_credential(name: str) -> bool:
    """Remove ``name`` from the user-wide credential store.

    Returns ``True`` if an entry was removed, ``False`` if it was not stored.
    """
    validate_credential_name(name)
    entries, shown = _read_document()
    if name not in entries:
        return False
    del entries[name]
    _write_store(entries, shown)
    return True


def _status(name: str, stored: set[str], error: str | None) -> CredentialStatus:
    if os.environ.get(name, "").strip():
        return {"configured": True, "source": "environment"}
    if name in stored:
        return {"configured": True, "source": "store"}
    if error is not None:
        return {"configured": False, "source": "error", "error": error}
    return {"configured": False, "source": "none"}


def _stored_names() -> tuple[set[str], str | None]:
    """Stored names, or the reason the store is unreadable.

    Status views must not present a broken store as merely unconfigured, nor
    fail outright, so the read error is returned rather than raised.
    """
    try:
        return set(_read_store()), None
    except CredentialError as exc:
        return set(), str(exc)


def credential_status(name: str) -> CredentialStatus:
    """Return non-secret status for ``name``."""
    validate_credential_name(name)
    stored, error = _stored_names()
    return _status(name, stored, error)


def credential_statuses(
    names: list[str] | set[str] | tuple[str, ...],
) -> dict[str, CredentialStatus]:
    """Return non-secret statuses for all stored and requested credential names."""
    stored, error = _stored_names()
    requested = {
        name
        for name in names
        if isinstance(name, str) and CREDENTIAL_NAME_PATTERN.fullmatch(name)
    }
    return {name: _status(name, stored, error) for name in sorted(stored | requested)}
