"""A library's declared auth, read from its manifest and never from code.

The manifest's ``auth`` section is validated by
:func:`clauz3.libraries.manifest.check_auth`; this module turns it into an
:class:`AuthSpec` the host uses to run consent, refresh tokens and check the
scope an effect needs.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from clauz3.libraries.discovery import global_library_root
from clauz3.libraries.layout import TOOLS_PACKAGES, project_dir, trusted_dirs
from clauz3.libraries.manifest import read_source_manifest


class AuthError(ValueError):
    """Auth is misdeclared, or a service or scope is unknown."""


@dataclass(frozen=True)
class Scope:
    name: str
    description: str
    provider_scopes: tuple[str, ...] = ()
    includes: tuple[str, ...] = ()


@dataclass(frozen=True)
class OAuthConfig:
    authorization_url: str
    token_url: str
    revocation_url: str | None = None
    registration_url: str | None = None
    client_id: str | None = None
    resource: str | None = None
    pkce: bool = True


@dataclass(frozen=True)
class TokenConfig:
    instructions: str
    documentation: str | None = None
    validation_url: str | None = None


@dataclass(frozen=True)
class AuthSpec:
    """One service's declared auth."""

    service: str
    title: str
    kind: Literal["oauth", "token"]
    scopes: Mapping[str, Scope]
    effects: Mapping[str, str] = field(default_factory=dict)
    documentation: str | None = None
    oauth: OAuthConfig | None = None
    token: TokenConfig | None = None
    domain: str = ""

    def scope(self, name: str) -> Scope:
        if name not in self.scopes:
            declared = ", ".join(sorted(self.scopes))
            raise AuthError(
                f"{self.service} has no {name!r} scope; it declares {declared}"
            )
        return self.scopes[name]

    def closure(self, names: Iterable[str]) -> frozenset[str]:
        """The named scopes and every scope they include.

        >>> spec = AuthSpec("notes", "Notes", "token", {
        ...     "read": Scope("read", "Read"),
        ...     "write": Scope("write", "Write", includes=("read",))})
        >>> sorted(spec.closure(["write"]))
        ['read', 'write']
        """
        seen: set[str] = set()
        pending = list(names)
        while pending:
            name = pending.pop()
            if name not in seen:
                seen.add(name)
                pending.extend(self.scope(name).includes)
        return frozenset(seen)

    def provider_scopes(self, names: Iterable[str]) -> list[str]:
        """OAuth scope strings for ``names`` and what they include, deduplicated."""
        result: list[str] = []
        for name in sorted(self.closure(names)):
            for value in self.scope(name).provider_scopes:
                if value not in result:
                    result.append(value)
        return result

    def identity(self) -> str:
        """Who a grant for this service was issued through: the declaring
        library and its provider endpoints. A grant made through one library
        is never handed to another that merely reuses the service name.

        >>> AuthSpec("n", "N", "token", {}, domain="notes",
        ...          token=TokenConfig("x", validation_url="https://v")).identity()
        'notes|token|https://v|'
        """
        parts: tuple[str, ...]
        if self.oauth is not None:
            parts = (
                self.oauth.authorization_url,
                self.oauth.token_url,
                self.oauth.resource or "",
            )
        else:
            assert self.token is not None
            parts = (self.token.validation_url or "", self.token.documentation or "")
        return "|".join((self.domain, self.kind, *parts))

    def scope_for_effect(self, effect: str) -> str:
        if effect not in self.effects:
            raise AuthError(
                f"effect {effect!r} is not listed in {self.service}'s auth.effects, "
                "so it cannot get a token"
            )
        return self.effects[effect]

    def describe(self, scope: str, keeping: Iterable[str] = ()) -> str:
        """Plain words for a request, as the Connect card and consent page say it.

        >>> spec = AuthSpec("notes", "Notes", "token", {
        ...     "read": Scope("read", "R"), "admin": Scope("admin", "A")})
        >>> spec.describe("read")
        'Grant Notes read access'
        >>> spec.describe("read", keeping=["admin"])
        'Grant Notes read access, keeping the admin access already granted'
        """
        self.scope(scope)
        text = f"Grant {self.title} {scope} access"
        kept = sorted(keeping)
        if kept:
            text += f", keeping the {', '.join(kept)} access already granted"
        return text

    def granted_by(self, returned: str | None, wanted: Iterable[str]) -> frozenset[str]:
        """The wanted scopes a token response grants, with what they include.

        A response without ``scope`` grants what was asked (RFC 6749 5.1).
        Providers separate scopes with spaces or, in some cases, commas, and
        some echo only the strongest scope, so a granted scope also grants
        the scopes it includes.

        >>> spec = AuthSpec("notes", "Notes", "oauth", {
        ...     "read": Scope("read", "R", ("notes.read",)),
        ...     "write": Scope("write", "W", ("notes.write",), ("read",))})
        >>> sorted(spec.granted_by("notes.read", ["read", "write"]))
        ['read']
        >>> sorted(spec.granted_by(None, ["read", "write"]))
        ['read', 'write']
        >>> sorted(spec.granted_by("notes.write", ["read", "write"]))
        ['read', 'write']
        >>> sorted(spec.granted_by("notes.read,notes.write", ["read", "write"]))
        ['read', 'write']
        """
        names = frozenset(wanted)
        if returned is None:
            return names
        given = set(returned.replace(",", " ").split())
        direct = [
            name for name in names if set(self.scope(name).provider_scopes) <= given
        ]
        return self.closure(direct) & names


def auth_spec(manifest: Mapping[str, Any]) -> AuthSpec | None:
    """The :class:`AuthSpec` of a validated manifest, or ``None`` without auth."""
    auth = manifest.get("auth")
    if auth is None:
        return None
    oauth = auth.get("oauth")
    token = auth.get("token")
    return AuthSpec(
        service=auth["service"],
        title=auth["title"],
        kind=auth["kind"],
        documentation=auth.get("documentation"),
        scopes={
            entry["name"]: Scope(
                name=entry["name"],
                description=entry["description"],
                provider_scopes=tuple(entry.get("provider_scopes", ())),
                includes=tuple(entry.get("includes", ())),
            )
            for entry in auth["scopes"]
        },
        effects={entry["effect"]: entry["scope"] for entry in auth.get("effects", [])},
        oauth=OAuthConfig(**oauth) if oauth is not None else None,
        token=TokenConfig(**token) if token is not None else None,
        domain=manifest["name"],
    )


def specs_for(trusted_roots: Iterable[Path]) -> dict[str, AuthSpec]:
    """Declared auth of exactly these trusted roots (``.../<domain>/trusted``).

    Only the manifest beside each trusted root is read, so a ``cz3tools``
    directory the agent can write to, or a sibling domain nobody selected,
    cannot declare or redirect a service. Library code is never imported.
    Two libraries declaring one service is an error, since a token would
    then be shared between libraries the user approved separately.
    """
    found: dict[str, AuthSpec] = {}
    for trusted in trusted_roots:
        tools = next((p for p in trusted.parents if p.name in TOOLS_PACKAGES), None)
        if tools is None:
            continue  # not a library layout, so it declares no service
        domain = trusted.parent.relative_to(tools).as_posix()
        manifest = read_source_manifest(tools, domain)
        spec = auth_spec(manifest) if manifest is not None else None
        if spec is None:
            continue
        previous = found.get(spec.service)
        if previous is not None and previous.domain != spec.domain:
            raise AuthError(
                f"service {spec.service!r} is declared by both "
                f"{previous.domain} and {spec.domain}"
            )
        found[spec.service] = spec
    return found


def specs_in(tools_roots: Iterable[Path]) -> dict[str, AuthSpec]:
    """Declared auth of every library below ``cz3tools`` directories."""
    return specs_for(t for tools in tools_roots for t in trusted_dirs(tools))


def installed_specs(project: Path) -> dict[str, AuthSpec]:
    """Services of libraries the operator installed, for this project.

    That is ``clauz3 install`` copies (``<project>/.clauz3``) and user-wide
    installs, never the project's own ``cz3tools`` directory, which the
    agent can write to. A service declared twice is refused.
    """
    roots = [
        root / pkg
        for root in (project_dir(project), global_library_root())
        for pkg in TOOLS_PACKAGES
    ]
    return specs_in(root for root in roots if root.is_dir())


def find_spec_for(service: str, trusted_roots: Iterable[Path] | None) -> AuthSpec:
    """The auth ``service`` is declared with by one of ``trusted_roots``.

    Without trusted roots there is nothing to trust, so this fails closed
    rather than searching the import path.
    """
    if trusted_roots is None:
        raise AuthError(
            f"cannot resolve service {service!r}: no trusted roots are known "
            "to this process"
        )
    specs = specs_for(trusted_roots)
    if service not in specs:
        raise AuthError(
            f"no trusted library declares auth for service {service!r}; "
            "install and select the library that provides it"
        )
    return specs[service]
