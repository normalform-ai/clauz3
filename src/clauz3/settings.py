"""Library settings: declared in a manifest, stored by the host, read by trusted code.

A library's ``clauz3.yaml`` lists the settings it reads under ``settings``
(see ``docs/reference/library-manifests.md``). Each has an uppercase name, a
one-line description, an optional documentation link, whether it is secret
or required, and an optional default and format (``url``) or ``choices``.

Values resolve in this order:

1. the environment of the process that runs Clauz3 (``CLAUZ3_SEARCH_URL=...``);
2. the host's store (``credentials.json`` under ``$CLAUZ3_HOME``, mode
   ``0600``), written by ``clauz3 settings set`` or the Libraries page;
3. the manifest's ``default``.

This is the order :func:`clauz3.credentials.get_credential` already uses,
and the store is the same one: a secret setting is a credential. Neither the
store nor this module is reachable from agent programs (both are on the
untrusted-import denylist), and statuses never carry a secret's value.

Trusted effects read a setting inside the effect body, at call time::

    from clauz3.settings import require_setting

    endpoint = require_setting(__file__, "CLAUZ3_SEARCH_URL")

``__file__`` locates the library's own manifest, so the declaration (and its
default and validation) has one source, and an undeclared name is refused.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict

from clauz3.credentials import (
    CredentialError,
    delete_credential,
    set_credential,
    stored_credentials,
)
from clauz3.libraries.discovery import global_library_root
from clauz3.libraries.layout import (
    TOOLS_PACKAGES,
    layer_location,
    project_dir,
    trusted_dirs,
)
from clauz3.libraries.manifest import URL_PATTERN, ManifestError, read_manifest

State = Literal["set", "missing", "unset", "invalid", "error"]
Source = Literal["environment", "store", "default", "none"]


#: What the agent (through tools(), libraries() or a failed run) is told when
#: the store cannot be read; the cause, with the store's path, is for the
#: operator's own commands.
STORE_UNREADABLE = (
    "The Clauz3 credential store cannot be read, so no stored setting can be "
    "used. Run `clauz3 credentials list` for the cause."
)


class SettingError(ValueError):
    """A setting is undeclared, missing or invalid. Never carries a secret value."""


@dataclass(frozen=True)
class Setting:
    """One setting a library declares in its manifest."""

    name: str
    description: str
    documentation: str = ""
    secret: bool = False
    required: bool = False
    default: str | None = None
    format: str = "text"
    choices: tuple[str, ...] = ()

    @classmethod
    def from_manifest(cls, entry: dict[str, Any]) -> Setting:
        return cls(
            name=entry["name"],
            description=entry["description"],
            documentation=entry.get("documentation", ""),
            secret=entry.get("secret", False),
            required=entry.get("required", False),
            default=entry.get("default"),
            format=entry.get("format", "text"),
            choices=tuple(entry.get("choices", ())),
        )

    def problem(self, value: str) -> str | None:
        """Why ``value`` is not acceptable, without repeating a secret.

        >>> url = Setting("U", "Endpoint", format="url")
        >>> url.problem("https://search.example/api") is None
        True
        >>> url.problem("search.example")
        'U must be an http:// or https:// URL'
        >>> Setting("B", "Backend", choices=("gog", "pa")).problem("x")
        'B must be one of: gog, pa'
        """
        if self.format == "url" and not URL_PATTERN.fullmatch(value):
            return f"{self.name} must be an http:// or https:// URL"
        if self.choices and value not in self.choices:
            return f"{self.name} must be one of: {', '.join(self.choices)}"
        return None


class SettingStatus(TypedDict):
    """What the CLI, the Libraries page and the agent may see of a setting."""

    library: str
    name: str
    description: str
    documentation: str
    secret: bool
    required: bool
    format: str
    choices: list[str]
    state: State
    source: Source
    #: The manifest default, and the effective value of a non-secret setting.
    default: NotRequired[str]
    value: NotRequired[str]
    #: Why the setting is missing, invalid or unreadable; never a secret value.
    problem: NotRequired[str]


def declared_settings(manifest: dict[str, Any] | None) -> list[Setting]:
    """A manifest's settings, plus credentials named by its setup steps.

    ``requirements.setup[].credentials`` predates ``settings``; each name it
    lists is an optional secret setting described by its step.

    >>> declared_settings({"settings": [{"name": "A", "description": "a"}],
    ...     "requirements": {"setup": [{"title": "Key", "credentials": ["A", "K"]}]}})
    ... # doctest: +NORMALIZE_WHITESPACE
    [Setting(name='A', description='a', documentation='', secret=False,
             required=False, default=None, format='text', choices=()),
     Setting(name='K', description='Key', documentation='', secret=True,
             required=False, default=None, format='text', choices=())]
    """
    if manifest is None:
        return []
    result = {
        entry["name"]: Setting.from_manifest(entry)
        for entry in manifest.get("settings", [])
    }
    for step in manifest.get("requirements", {}).get("setup", []):
        for name in step.get("credentials", []):
            result.setdefault(
                name,
                Setting(
                    name,
                    step["title"],
                    documentation=step.get("documentation", ""),
                    secret=True,
                ),
            )
    return list(result.values())


def _guidance(library: str, setting: Setting) -> str:
    """How to set ``setting``, for errors the user or the agent reads."""
    docs = f" See {setting.documentation}." if setting.documentation else ""
    return (
        f"Set it on the Libraries page in clauz3 ui, or run "
        f"`clauz3 settings set {library} {setting.name}`, or export "
        f"{setting.name} before starting Clauz3.{docs}"
    )


def setting_status(
    library: str,
    setting: Setting,
    stored: dict[str, str] | None = None,
    store_error: str | None = None,
    displayable: set[str] | frozenset[str] = frozenset(),
) -> SettingStatus:
    """The state of one setting, resolving environment, store, then default.

    ``stored`` is the host store's contents, read once by the caller, and
    ``displayable`` the names it saved as non-secret settings: only those
    stored values (and defaults) are ever echoed.

    >>> s = Setting("CLAUZ3_DOCTEST_URL", "Endpoint", format="url", required=True)
    >>> setting_status("lib", s, {})["state"]
    'missing'
    >>> status = setting_status("lib", s, {"CLAUZ3_DOCTEST_URL": "ftp://x"},
    ...     displayable={"CLAUZ3_DOCTEST_URL"})
    >>> status["state"], status["source"], status["problem"][:54]
    ('invalid', 'store', 'CLAUZ3_DOCTEST_URL must be an http:// or https:// URL.')
    >>> key = Setting("CLAUZ3_DOCTEST_KEY", "Key", secret=True)
    >>> status = setting_status("lib", key, {"CLAUZ3_DOCTEST_KEY": "hunter2"})
    >>> status["state"], status["source"], "value" in status
    ('set', 'store', False)
    """
    status: SettingStatus = {
        "library": library,
        "name": setting.name,
        "description": setting.description,
        "documentation": setting.documentation,
        "secret": setting.secret,
        "required": setting.required,
        "format": setting.format,
        "choices": list(setting.choices),
        "state": "unset",
        "source": "none",
    }
    if setting.default is not None:
        status["default"] = setting.default
    value, source = _resolve(setting, stored or {}, store_error)
    if store_error is not None and source != "environment":
        # Never let a default stand in for a value the store may hold.
        status["state"] = "error"
        status["problem"] = STORE_UNREADABLE
        return status
    if value is None:
        if setting.required:
            status["state"] = "missing"
            status["problem"] = (
                f"{setting.name} is not set. {_guidance(library, setting)}"
            )
        return status
    status["source"] = source
    # Only defaults and values saved as non-secret settings are echoed: the
    # environment is the operator's own, and a value saved any other way (a
    # secret, or with clauz3 credentials set) stays write-only.
    if not setting.secret and (
        source == "default" or (source == "store" and setting.name in displayable)
    ):
        status["value"] = value
    if problem := setting.problem(value):
        status["state"] = "invalid"
        status["problem"] = f"{problem}. {_guidance(library, setting)}"
    else:
        status["state"] = "set"
    return status


def _resolve(
    setting: Setting, stored: dict[str, str], store_error: str | None = None
) -> tuple[str | None, Source]:
    """The effective value and where it came from.

    With an unreadable store only the environment can answer; the caller
    reports ``store_error`` rather than falling back to the default.
    """
    if value := os.environ.get(setting.name, "").strip():
        return value, "environment"
    if store_error is not None:
        return None, "none"
    if value := stored.get(setting.name, "").strip():
        return value, "store"
    if setting.default is not None:
        return setting.default, "default"
    return None, "none"


def _store() -> tuple[dict[str, str], set[str], str | None]:
    """The host store, its displayable names, or why it cannot be read.

    Statuses must not fail, so the error is returned, not raised.
    """
    try:
        values, displayable = stored_credentials()
    except CredentialError as exc:
        return {}, set(), str(exc)
    return values, displayable, None


def secret_names(manifests: Iterable[dict[str, Any] | None]) -> set[str]:
    """Names any of ``manifests`` declares secret.

    Values are stored by name, so one library calling a name secret keeps
    another library's non-secret declaration of it from displaying the value.
    """
    return {
        setting.name
        for manifest in manifests
        for setting in declared_settings(manifest)
        if setting.secret
    }


def library_statuses(
    manifests: dict[str, dict[str, Any] | None],
    known: Iterable[dict[str, Any] | None] = (),
) -> dict[str, list[SettingStatus]]:
    """Statuses of every declared setting, by library (domain) name.

    A name is treated as secret if ``manifests`` or any manifest in ``known``
    (every other library the caller knows of) declares it secret.
    """
    stored, displayable, error = _store()
    secrets = secret_names([*manifests.values(), *known])
    return {
        library: [
            setting_status(
                library,
                replace(setting, secret=True) if setting.name in secrets else setting,
                stored,
                error,
                displayable,
            )
            for setting in declared_settings(manifest)
        ]
        for library, manifest in manifests.items()
        if declared_settings(manifest)
    }


def setup_problem(statuses: list[SettingStatus]) -> str | None:
    """One sentence on why a library needs setup, or None if it is ready.

    An unset optional setting never blocks. A missing required one does, and
    so does any invalid value or an unreadable store (every read then fails).

    >>> setup_problem([{"name": "U", "required": True, "state": "missing",
    ...     "problem": "U is not set."}])
    'U is not set.'
    >>> setup_problem([{"name": "K", "required": False, "state": "unset"}]) is None
    True
    """
    problems = [
        status.get("problem", f"{status['name']} is not usable")
        for status in statuses
        if status["state"] in {"invalid", "error"}
        or (status["required"] and status["state"] == "missing")
    ]
    return " ".join(problems) or None


def _read_manifests(
    domains: dict[str, Path],
) -> tuple[dict[str, dict[str, Any] | None], dict[str, str]]:
    """Each library's manifest, and why any cannot be read.

    A broken manifest is reported for its library, not raised: one library's
    metadata must not stop the agent listing the others.
    """
    manifests: dict[str, dict[str, Any] | None] = {}
    unreadable: dict[str, str] = {}
    for domain, path in domains.items():
        try:
            manifests[domain] = read_manifest(path, domain)
        except (ManifestError, OSError) as exc:
            unreadable[domain] = str(exc)
    return manifests, unreadable


def setup_problems(domains: dict[str, Path]) -> dict[str, str]:
    """Installed libraries that need setup before their effects can run.

    ``domains`` maps each library name to its installed directory (the one
    holding ``clauz3.yaml`` and ``trusted/``). A library whose manifest cannot
    be read is not listed (see :func:`manifest_problems`): its settings are
    unknown, and its effects may not read any.
    """
    return {
        domain: problem
        for domain, entries in library_statuses(_read_manifests(domains)[0]).items()
        if (problem := setup_problem(entries))
    }


def manifest_problems(domains: dict[str, Path]) -> dict[str, str]:
    """The libraries among ``domains`` whose manifest cannot be read, and why."""
    return _read_manifests(domains)[1]


def operator_domains(project: Path) -> dict[str, Path]:
    """Libraries the operator installed for ``project``, by domain.

    That is ``clauz3 install`` copies (``<project>/.clauz3``) and user-wide
    installs, as for service connections, never the project's own
    ``cz3tools`` directory: the agent can write a manifest there, and a
    declaration it controls must not resolve host values (``is not set`` /
    ``must be one of`` would answer questions about them) or open a form
    that saves into the host store.
    """
    found: dict[str, Path] = {}
    for root in (global_library_root(), project_dir(project)):
        for package in TOOLS_PACKAGES:
            for trusted in trusted_dirs(root / package):
                found[layer_location(trusted)[1]] = trusted.parent
    return found


def project_setup_problems(project: Path, domains: Iterable[str]) -> dict[str, str]:
    """The operator-installed ``domains`` of ``project`` that need setup."""
    operator = operator_domains(project)
    return setup_problems({d: operator[d] for d in domains if d in operator})


def declared_setting(
    manifests: Mapping[str, dict[str, Any] | None], library: str, name: str
) -> Setting:
    """``library``'s declaration of ``name``, secret if any manifest says so.

    Saving and prompting follow the same rule as display, so a value is never
    stored as displayable while another library calls its name secret.
    """
    setting = find_setting(manifests.get(library), library, name)
    if setting.name in secret_names(manifests.values()):
        return replace(setting, secret=True)
    return setting


def find_setting(manifest: dict[str, Any] | None, library: str, name: str) -> Setting:
    """The declaration of ``name`` in ``library``'s manifest, or a clear error."""
    for setting in declared_settings(manifest):
        if setting.name == name:
            return setting
    declared = ", ".join(s.name for s in declared_settings(manifest)) or "none"
    raise SettingError(
        f"library {library} does not declare a setting {name} (it declares: {declared})"
    )


def save_setting(setting: Setting, value: str) -> None:
    """Validate ``value`` and save it in the host store."""
    cleaned = value.strip()
    if not cleaned:
        raise SettingError(f"enter a value for {setting.name}")
    if problem := setting.problem(cleaned):
        raise SettingError(problem)
    set_credential(setting.name, cleaned, displayable=not setting.secret)


def clear_setting(setting: Setting) -> bool:
    """Remove a stored value; the environment and the default still apply."""
    return delete_credential(setting.name)


def _module_library(module_file: str) -> tuple[str, Path]:
    """The library a trusted module belongs to, and its directory."""
    path = Path(module_file).parent
    for candidate in (path, *path.parents):
        if candidate.name == "trusted":
            return layer_location(candidate)[1], candidate.parent
    raise SettingError(f"{module_file} is not inside a library's trusted/ directory")


def get_setting(module_file: str, name: str) -> str | None:
    """The value of a setting the calling library declares, or None if unset.

    For trusted effect bodies: pass ``__file__``. An invalid value raises
    :class:`SettingError` rather than reaching the network.
    """
    library, directory = _module_library(module_file)
    setting = find_setting(read_manifest(directory, library), library, name)
    stored, _, error = _store()
    value, source = _resolve(setting, stored, error)
    if error is not None and source != "environment":
        raise SettingError(STORE_UNREADABLE)
    if value is not None and (problem := setting.problem(value)):
        raise SettingError(
            f"library {library}: {problem}. {_guidance(library, setting)}"
        )
    return value


def require_setting(module_file: str, name: str) -> str:
    """Like :func:`get_setting`, but a missing value raises, saying how to set it."""
    value = get_setting(module_file, name)
    if value is None:
        library, directory = _module_library(module_file)
        setting = find_setting(read_manifest(directory, library), library, name)
        raise SettingError(
            f"library {library} needs {name}: {setting.description} "
            f"{_guidance(library, setting)}"
        )
    return value
