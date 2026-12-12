"""The host's store of service grants, outside every workspace.

A grant has two parts:

* metadata (service, granted scopes, expiry, the provider endpoints used to
  refresh and revoke) in ``connections.json`` under the Clauz3 state
  directory (``$CLAUZ3_HOME`` or ``$XDG_DATA_HOME/clauz3``), mode ``0600``;
* secrets (access and refresh tokens) in the OS keychain when one is
  available, otherwise in ``connection-tokens.json`` beside it, also ``0600``.

``CLAUZ3_CREDENTIAL_BACKEND=file`` or ``=keychain`` forces a backend. The
metadata records which backend holds each grant's secrets, so changing the
setting later does not lose a connection.

Untrusted programs cannot import this module (``clauz3.auth`` is in
:data:`clauz3.imports_policy.DISALLOWED_CLAUZ3_MODULES`), and nothing here
writes inside a project.
"""

import json
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from functools import wraps
from pathlib import Path
from typing import Any, Protocol, TypeVar, cast
from uuid import uuid4

from clauz3.libraries.discovery import global_library_root

CONNECTIONS_FILE = "connections.json"
TOKENS_FILE = "connection-tokens.json"
KEYCHAIN_SERVICE = "clauz3"
MAX_STORE_BYTES = 256_000
#: Refresh this many seconds before the provider's stated expiry.
EXPIRY_MARGIN_SECONDS = 60


class StoreError(ValueError):
    """The grant store is unreadable or would be written unsafely."""


@dataclass(frozen=True)
class Grant:
    """Non-secret metadata for one service's connection."""

    service: str
    kind: str
    scopes: tuple[str, ...]
    backend: str
    granted_at: float
    expires_at: float | None = None
    client_id: str | None = None
    token_url: str | None = None
    revocation_url: str | None = None
    #: The RFC 8707 resource the token was issued for, sent again on refresh.
    resource: str | None = None
    #: :meth:`clauz3.auth.spec.AuthSpec.identity` of the library and provider
    #: it was granted through; a grant only serves that identity.
    identity: str | None = None

    def covers(self, scope: str) -> bool:
        return scope in self.scopes

    def expired(self, now: float | None = None) -> bool:
        """Whether the access token should be refreshed before use.

        >>> Grant("n", "oauth", ("read",), "file", 0.0, expires_at=100.0).expired(30)
        False
        >>> Grant("n", "oauth", ("read",), "file", 0.0, expires_at=100.0).expired(50)
        True
        >>> Grant("n", "token", ("read",), "file", 0.0).expired(1e12)
        False
        """
        if self.expires_at is None:
            return False
        moment = time.time() if now is None else now
        return moment >= self.expires_at - EXPIRY_MARGIN_SECONDS


@dataclass(frozen=True)
class RegisteredClient:
    """A client the host registered with a provider (RFC 7591)."""

    client_id: str
    client_secret: str | None = None


@dataclass(frozen=True)
class Secrets:
    access_token: str
    refresh_token: str | None = None


class SecretBackend(Protocol):
    name: str

    def get(self, key: str) -> str | None: ...

    def set(self, key: str, value: str) -> None: ...

    def delete(self, key: str) -> None: ...


def state_root() -> Path:
    return global_library_root()


def _no_symlinks(path: Path) -> None:
    root = state_root()
    for candidate in (path, *path.parents):
        if candidate == root:
            return
        if candidate.is_symlink():
            raise StoreError(f"refusing to use symbolic link for grants: {candidate}")


def _read_private_json(path: Path) -> dict[str, Any]:
    _no_symlinks(path)
    if not path.exists():
        return {}
    if not path.is_file():
        raise StoreError(f"grant store is not a regular file: {path}")
    if path.stat().st_size > MAX_STORE_BYTES:
        raise StoreError(f"grant store is too large: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise StoreError(f"grant store {path} must be a JSON object")
    return data


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    """Hold an exclusive lock for a read-modify-write of ``path``.

    Flows finish on several threads, and the session bridge, the workspace
    server and the CLI can write the same store, so each update of a file is
    serialised across threads and processes.
    """
    # Imported here: fcntl is POSIX-only, and importing clauz3.auth (which
    # proving any stdlib:auth program does) must work on every platform.
    import fcntl

    lock = path.with_name(path.name + ".lock")
    _no_symlinks(lock)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing the descriptor releases the lock


F = TypeVar("F", bound=Callable[..., Any])


def _exclusive(method: F) -> F:
    """Run a store method under the lock of the file it rewrites."""

    @wraps(method)
    def locked(self: Any, *args: Any, **kwargs: Any) -> Any:
        with _locked(self.path):
            return method(self, *args, **kwargs)

    return cast(F, locked)


def _write_private_json(path: Path, data: dict[str, Any]) -> None:
    _no_symlinks(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2, sort_keys=True) + "\n"
    if len(payload.encode("utf-8")) > MAX_STORE_BYTES:
        raise StoreError(f"grant store would exceed {MAX_STORE_BYTES} bytes")
    temporary = path.with_suffix(f".{uuid4().hex}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(payload)
    temporary.replace(path)


class FileBackend:
    """Secrets in a ``0600`` JSON file under the state directory."""

    name = "file"

    def __init__(self, path: Path | None = None) -> None:
        self._path = path

    @property
    def path(self) -> Path:
        return self._path or state_root() / TOKENS_FILE

    def get(self, key: str) -> str | None:
        value = _read_private_json(self.path).get(key)
        return value if isinstance(value, str) else None

    @_exclusive
    def set(self, key: str, value: str) -> None:
        data = _read_private_json(self.path)
        data[key] = value
        _write_private_json(self.path, data)

    @_exclusive
    def delete(self, key: str) -> None:
        data = _read_private_json(self.path)
        if data.pop(key, None) is not None:
            _write_private_json(self.path, data)


class KeychainBackend:
    """Secrets in the OS keychain through :mod:`keyring`."""

    name = "keychain"

    def __init__(self) -> None:
        # Imported here so the CLI's cold start does not load keyring.
        import keyring

        self._keyring = keyring

    def get(self, key: str) -> str | None:
        with self._errors():
            return self._keyring.get_password(KEYCHAIN_SERVICE, key)

    def set(self, key: str, value: str) -> None:
        with self._errors():
            self._keyring.set_password(KEYCHAIN_SERVICE, key, value)

    def delete(self, key: str) -> None:
        if self.get(key) is not None:
            with self._errors():
                self._keyring.delete_password(KEYCHAIN_SERVICE, key)

    @contextmanager
    def _errors(self) -> Iterator[None]:
        """Report a locked or unavailable keychain as a :class:`StoreError`,
        the error every caller of the store already handles."""
        from keyring.errors import KeyringError

        try:
            yield
        except KeyringError as exc:
            raise StoreError(f"the OS keychain refused the request: {exc}") from exc


def keychain_available() -> bool:
    """Whether :mod:`keyring` has a real OS keychain backend here."""
    import keyring
    from keyring.backends import fail

    backend = keyring.get_keyring()
    return not isinstance(backend, fail.Keyring) and backend.priority > 0


def backend_named(name: str) -> SecretBackend:
    if name == "file":
        return FileBackend()
    if name == "keychain":
        return KeychainBackend()
    raise StoreError(f"unknown credential backend {name!r}; use file or keychain")


def default_backend() -> SecretBackend:
    chosen = os.environ.get("CLAUZ3_CREDENTIAL_BACKEND", "").strip()
    if chosen:
        return backend_named(chosen)
    return KeychainBackend() if keychain_available() else FileBackend()


def _secret_key(service: str) -> str:
    return f"connection:{service}"


class GrantStore:
    """Grants by service: metadata in ``connections.json``, secrets in a backend."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = root

    @property
    def path(self) -> Path:
        # Resolved on use: the process-wide host is built at import, before a
        # test or the workspace server has chosen CLAUZ3_HOME.
        return (self.root or state_root()) / CONNECTIONS_FILE

    def _section(self, name: str) -> dict[str, dict[str, Any]]:
        section = _read_private_json(self.path).get(name, {})
        if not isinstance(section, dict):
            raise StoreError(f"grant store {self.path} has invalid {name}")
        return section

    def _index(self) -> dict[str, dict[str, Any]]:
        return self._section("connections")

    def _write(
        self,
        connections: dict[str, dict[str, Any]] | None = None,
        clients: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        _write_private_json(
            self.path,
            {
                "version": 1,
                "connections": self._index() if connections is None else connections,
                "clients": self._section("clients") if clients is None else clients,
            },
        )

    # Registered clients, so a provider sees one Clauz3 app per service, not
    # a new registration on every connect.

    def client(self, service: str, registration_url: str) -> RegisteredClient | None:
        key = _client_key(service, registration_url)
        entry = self._section("clients").get(key)
        if entry is None:
            return None
        secret = None
        if entry.get("has_secret"):
            secret = backend_named(entry["backend"]).get(f"client:{key}")
            if secret is None:
                return None  # its secret is gone; register again
        return RegisteredClient(entry["client_id"], secret)

    @_exclusive
    def save_client(
        self,
        service: str,
        registration_url: str,
        client: RegisteredClient,
        backend: SecretBackend | None = None,
    ) -> None:
        key = _client_key(service, registration_url)
        chosen = backend or default_backend()
        if client.client_secret is not None:
            chosen.set(f"client:{key}", client.client_secret)
        clients = self._section("clients")
        clients[key] = {
            "service": service,
            "registration_url": registration_url,
            "client_id": client.client_id,
            "has_secret": client.client_secret is not None,
            "backend": chosen.name,
        }
        self._write(clients=clients)

    @_exclusive
    def forget_client(self, service: str, registration_url: str) -> None:
        key = _client_key(service, registration_url)
        clients = self._section("clients")
        entry = clients.pop(key, None)
        if entry is None:
            return
        if entry.get("has_secret"):
            backend_named(entry["backend"]).delete(f"client:{key}")
        self._write(clients=clients)

    def client_secret(self, service: str, client_id: str) -> str | None:
        """The stored secret of ``service``'s registered client ``client_id``."""
        for entry in self._section("clients").values():
            if entry["service"] == service and entry["client_id"] == client_id:
                client = self.client(service, entry["registration_url"])
                return client.client_secret if client is not None else None
        return None

    def grants(self) -> list[Grant]:
        return [_grant(entry) for _, entry in sorted(self._index().items())]

    def get(self, service: str) -> Grant | None:
        entry = self._index().get(service)
        return _grant(entry) if entry is not None else None

    def secrets(self, grant: Grant) -> Secrets | None:
        raw = backend_named(grant.backend).get(_secret_key(grant.service))
        if raw is None:
            return None
        data = json.loads(raw)
        return Secrets(data["access_token"], data.get("refresh_token"))

    @_exclusive
    def save(
        self, grant: Grant, secrets: Secrets, backend: SecretBackend | None = None
    ) -> Grant:
        chosen = backend or default_backend()
        saved = Grant(**{**asdict(grant), "backend": chosen.name})
        chosen.set(_secret_key(grant.service), json.dumps(asdict(secrets)))
        index = self._index()
        previous = index.get(grant.service)
        if previous is not None and previous["backend"] != chosen.name:
            backend_named(previous["backend"]).delete(_secret_key(grant.service))
        index[grant.service] = {**asdict(saved), "scopes": list(saved.scopes)}
        self._write(connections=index)
        return saved

    @_exclusive
    def delete_if_refresh(self, service: str, refresh_token: str) -> bool:
        """Delete the grant only if it still holds ``refresh_token``.

        A refresh another process won may already have rotated the grant; the
        loser's ``invalid_grant`` must not delete the winner's fresh tokens.
        """
        entry = self._index().get(service)
        if entry is None:
            return False
        current = self.secrets(_grant(entry))
        if current is not None and current.refresh_token != refresh_token:
            return False
        index = self._index()
        index.pop(service)
        backend_named(entry["backend"]).delete(_secret_key(service))
        self._write(connections=index)
        return True

    @_exclusive
    def delete(self, service: str) -> bool:
        index = self._index()
        entry = index.pop(service, None)
        if entry is None:
            return False
        backend_named(entry["backend"]).delete(_secret_key(service))
        self._write(connections=index)
        return True


def _client_key(service: str, registration_url: str) -> str:
    return f"{service} {registration_url}"


def _grant(entry: dict[str, Any]) -> Grant:
    return Grant(**{**entry, "scopes": tuple(entry["scopes"])})
