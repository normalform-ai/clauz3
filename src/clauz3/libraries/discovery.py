"""Read-only library discovery. Catalogue lookups never import or clone code."""

import json
import os
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from importlib.resources import as_file, files
from pathlib import Path
from typing import Any, NotRequired, TypedDict
from uuid import uuid4

from clauz3.libraries.layout import (
    LEGACY_TOOLS_PACKAGE,
    TOOLS_PACKAGE,
    TOOLS_PACKAGES,
    tools_dirs,
    trusted_dirs,
)
from clauz3.libraries.manifest import (
    ManifestError,
    load_yaml,
    parse_manifest,
    read_manifest,
    read_source_manifest,
    requirement_summaries,
    source_package,
)
from clauz3.libraries.registry import registry_entries

#: Libraries whose tools a newer bundled library now provides. Their copies
#: define effects with the same names, so they cannot be proved beside it.
SUPERSEDED: dict[str, tuple[str, ...]] = {
    "filesystem": ("coreutils", "editor", "find", "grep", "text"),
    "google_workspace/gmail": ("email",),
}


def superseded_message(library: str, stale: list[str]) -> str:
    """How to migrate a project that still holds superseded libraries.

    >>> superseded_message("filesystem", ["find", "grep"])[:58]
    'stdlib:filesystem now provides the tools of find, grep, wh'
    """
    bundle = library.split("/")[0]
    return (
        f"stdlib:{bundle} now provides the tools of {', '.join(stale)}, whose "
        "copies define effects with the same names. Remove those libraries "
        f"(from the Libraries view, or delete them under "
        f".clauz3/{TOOLS_PACKAGE}/), then "
        f"install stdlib:{bundle} again. Imports or contracts may have changed; "
        f"see the stdlib:{bundle} README."
    )


def legacy_layout_warning(domain: str, origin: str = "") -> str:
    """Report a library still in the pre-``cz3tools`` ``tools/`` layout.

    Its modules import ``tools.<domain>``, so it is installed unchanged under
    a ``tools/`` directory, where those imports resolve; the alias lets
    programs import it as ``cz3tools.<domain>`` too. ``origin`` is where a
    user-wide copy was installed from, if recorded.

    >>> print(legacy_layout_warning("slack"))
    ... # doctest: +NORMALIZE_WHITESPACE
    slack: this library uses the old tools/ layout. It installs unchanged under
    tools/slack/, where its own tools.slack imports resolve. Update it to
    cz3tools/, e.g. reinstall it from its source.
    >>> legacy_layout_warning("slack", "gh:acme/slack").rpartition(", ")[2]
    'e.g. reinstall it from its source with `clauz3 install -g gh:acme/slack --force`.'
    """
    fix = "e.g. reinstall it from its source"
    if origin:
        fix += f" with `clauz3 install -g {origin} --force`"
    return (
        f"{domain}: this library uses the old {LEGACY_TOOLS_PACKAGE}/ layout. It "
        f"installs unchanged under {LEGACY_TOOLS_PACKAGE}/{domain}/, where its own "
        f"{LEGACY_TOOLS_PACKAGE}.{domain.replace('/', '.')} imports resolve. "
        f"Update it to {TOOLS_PACKAGE}/, {fix}."
    )


def global_origin(domain: str) -> str:
    """Where the user-wide copy of ``domain`` was installed from, if recorded."""
    metadata = global_library_root() / "metadata" / domain / "library.json"
    data = json.loads(metadata.read_text()) if metadata.is_file() else {}
    origin = data.get("origin", "") if isinstance(data, dict) else ""
    return origin if isinstance(origin, str) else ""


@dataclass(frozen=True)
class Library:
    source: str
    description: str
    domains: tuple[str, ...]
    dependencies: tuple[str, ...] = ()
    requirements: tuple[str, ...] = ()
    url: str = ""
    visibility: str = "bundled"
    origin: str = ""
    title: str = ""
    manifests: tuple[dict[str, Any], ...] = ()
    #: Problems found without running the library, such as a legacy layout.
    warnings: tuple[str, ...] = ()
    #: The ref the shared registry pins, and its accreditation record there.
    ref: str = ""
    accreditation: str = ""


class LibraryRecord(TypedDict):
    source: str
    description: str
    domains: list[str]
    dependencies: list[str]
    requirements: list[str]
    url: str
    visibility: str
    installed: bool
    install_command: str
    origin: str
    title: str
    manifests: list[dict[str, Any]]
    warnings: list[str]
    problems: list[str]
    #: Why installed domains cannot run yet (required settings not set).
    setup: NotRequired[list[str]]
    # Absent from records built by embedders before the shared registry.
    ref: NotRequired[str]
    accreditation: NotRequired[str]


def global_library_root() -> Path:
    """User-wide storage, deliberately absent from runtime import/trusted roots."""
    if directory := os.environ.get("CLAUZ3_HOME"):
        return Path(directory).expanduser().resolve()
    data = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share")))
    return data.expanduser().resolve() / "clauz3"


def global_domain(source: str) -> str | None:
    if not source.startswith("global:"):
        return None
    domain = source.removeprefix("global:")
    if not re.fullmatch(r"[A-Za-z_][\w-]*(/[A-Za-z_][\w-]*)*", domain):
        raise ValueError(f"invalid global library name: {domain!r}")
    return domain


def library_from_manifests(
    source: str,
    domains: dict[str, dict[str, Any] | None],
    *,
    visibility: str,
    origin: str = "",
    title: str = "",
) -> Library:
    manifests = tuple(value for value in domains.values() if value is not None)
    return Library(
        source=source,
        description="\n".join(m["summary"] for m in manifests)
        or "Installed library; no description manifest provided.",
        domains=tuple(domains),
        dependencies=tuple(
            dict.fromkeys(d for m in manifests for d in m.get("dependencies", []))
        ),
        requirements=tuple(
            dict.fromkeys(r for m in manifests for r in requirement_summaries(m))
        ),
        visibility=visibility,
        origin=origin or source,
        title=title or ", ".join(m["title"] for m in manifests) or ", ".join(domains),
        manifests=manifests,
    )


def _catalog_cache(source: str) -> Path:
    return (
        global_library_root()
        / "catalog"
        / f"{sha256(source.encode()).hexdigest()}.json"
    )


def cache_library(
    source: str, domain_root: Path, domains: list[str], revision: str
) -> None:
    """Cache metadata during explicit install/review, never during listing."""
    data = {
        "source": source,
        "revision": revision,
        "domains": {d: read_source_manifest(domain_root, d) for d in domains},
    }
    path = _catalog_cache(source)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f".{uuid4().hex}.tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n")
    temporary.replace(path)


def catalog(*, fetch: bool = False) -> list[Library]:
    """Bundled libraries plus the shared registry's sources.

    The ``gh:`` sources come from the shared registry when it can be read
    (:mod:`clauz3.libraries.registry`), with each entry's pinned ref and
    accreditation, and otherwise from the built-in ``library_registry.yaml``.
    Only ``fetch=True`` (the listing commands) may refresh it over the
    network; install, setup and the UI read the cached copy.
    """
    registry = load_yaml(
        (files("clauz3") / "library_registry.yaml").read_text(), "library registry"
    )
    sources = registry.get("sources")
    if (
        set(registry) != {"sources"}
        or not isinstance(sources, list)
        or not all(isinstance(source, str) for source in sources)
        or len(set(sources)) != len(sources)
    ):
        raise ManifestError("library registry must contain a unique list of sources")
    entries = registry_entries(global_library_root() / "catalog", fetch=fetch)
    shared = {entry.source: entry for entry in entries or []}
    if entries is not None:
        bundled = [source for source in sources if source.startswith("stdlib:")]
        sources = [*bundled, *(s for s in shared if s not in bundled)]
    result = []
    for source in sources:
        if source.startswith("stdlib:"):
            bundle = source.removeprefix("stdlib:")
            with as_file(files("clauz3") / f"stdlib/{bundle}") as root:
                tools = next(
                    (root / pkg for pkg in TOOLS_PACKAGES if (root / pkg).is_dir()),
                    root / TOOLS_PACKAGE,
                )
                domain_names = [
                    trusted.parent.relative_to(tools).as_posix()
                    for trusted in trusted_dirs(tools)
                ]
                manifests = {d: read_source_manifest(tools, d) for d in domain_names}
                package = (
                    source_package(tools, domain_names[0]) if domain_names else None
                )
            result.append(
                library_from_manifests(
                    source,
                    manifests,
                    visibility="bundled",
                    title=package["title"] if package else "",
                )
            )
        elif _catalog_cache(source).is_file():
            path = _catalog_cache(source)
            data = json.loads(path.read_text())
            domains = {
                domain: parse_manifest(
                    json.dumps(value), label=str(path), domain=domain
                )
                if value is not None
                else None
                for domain, value in data["domains"].items()
            }
            result.append(
                library_from_manifests(source, domains, visibility="repository")
            )
        else:
            result.append(
                Library(
                    source=source,
                    domains=(),
                    visibility="repository",
                    title=source,
                    description=(
                        "Review installation to load this library's "
                        "description and setup requirements."
                    ),
                )
            )
    return [
        replace(
            lib,
            ref=shared[lib.source].ref,
            accreditation=shared[lib.source].accreditation,
        )
        if lib.source in shared
        else lib
        for lib in result
    ]


def installed_libraries(project: Path) -> list[Library]:
    """Installed manifests describe the selected copy, even without a registry entry."""
    grouped: dict[str, dict[str, dict[str, Any] | None]] = {}
    titles: dict[str, str] = {}
    seen: set[str] = set()
    for root in tools_dirs(project):
        for domain in sorted(_domains(root)):
            if domain in seen:
                continue
            seen.add(domain)
            directory = root / domain
            manifest = read_source_manifest(root, domain)
            origin_path = directory / ".clauz3-origin.json"
            if manifest is None and not origin_path.is_file():
                continue  # Preserve legacy registry discovery for older copies.
            source = f"project:{domain}"
            if origin_path.is_file():
                origin = json.loads(origin_path.read_text())
                if not isinstance(origin, dict) or not isinstance(
                    origin.get("source"), str
                ):
                    raise ManifestError(f"invalid library origin: {origin_path}")
                source = origin["source"]
            grouped.setdefault(source, {})[domain] = manifest
            package = source_package(root, domain)
            if package is not None:
                titles[source] = package["title"]
    return [
        library_from_manifests(
            source, domains, visibility="project", title=titles.get(source, "")
        )
        for source, domains in grouped.items()
    ]


def global_catalog() -> list[Library]:
    # Do not read or execute library source to list user-wide installations.
    # Sidecar metadata is written by the operator's install command.
    result = []
    seen: dict[str, str] = {}
    for pkg in TOOLS_PACKAGES:
        tools_root = global_library_root() / pkg
        for domain in sorted(_domains(tools_root)):
            if domain in seen:
                # Same state that makes ``global:<domain>`` installs fail.
                raise ValueError(
                    f"global library {domain!r} is present under both "
                    f"{seen[domain]}/ and {pkg}/ in {global_library_root()}; "
                    "keep one copy"
                )
            seen[domain] = pkg
            metadata = global_library_root() / "metadata" / domain / "library.json"
            data = json.loads(metadata.read_text()) if metadata.is_file() else {}
            if not isinstance(data, dict):
                raise ValueError(f"invalid library metadata: {metadata}")
            for key in ("description", "url", "origin"):
                if key in data and not isinstance(data[key], str):
                    raise ValueError(f"invalid {key} in {metadata}")
            for key in ("dependencies", "requirements"):
                if key in data and (
                    not isinstance(data[key], list)
                    or not all(isinstance(item, str) for item in data[key])
                ):
                    raise ValueError(f"invalid {key} in {metadata}")
            warnings = (
                (legacy_layout_warning(domain, data.get("origin", "")),)
                if pkg == LEGACY_TOOLS_PACKAGE
                else ()
            )
            manifest = read_manifest(tools_root / domain, domain)
            if manifest is not None:
                library = library_from_manifests(
                    f"global:{domain}",
                    {domain: manifest},
                    visibility="global",
                    origin=data.get("origin", ""),
                )
                result.append(
                    replace(
                        library,
                        dependencies=tuple(
                            "global:" + dep.removeprefix("stdlib:")
                            if dep.startswith("stdlib:")
                            else dep
                            for dep in library.dependencies
                        ),
                        warnings=warnings,
                    )
                )
                continue
            result.append(
                Library(
                    source=f"global:{domain}",
                    description=data.get("description", "User-wide trusted library."),
                    domains=(domain,),
                    dependencies=tuple(data.get("dependencies", [])),
                    requirements=tuple(data.get("requirements", [])),
                    url=data.get("url", ""),
                    visibility="global",
                    origin=data.get("origin", ""),
                    warnings=warnings,
                )
            )
    return result


def installed_domains(project: Path) -> set[str]:
    """Domains a project provides, installed under ``.clauz3/`` or authored."""
    return {domain for tools in tools_dirs(project) for domain in _domains(tools)}


def _domains(tools: Path) -> set[str]:
    return {
        # POSIX, as manifests and layer_location name nested domains.
        path.parent.relative_to(tools).as_posix()
        for path in tools.glob("**/trusted")
        if path.is_dir()
    }


_FULL_SHA = re.compile(r"[0-9a-f]{40}")


def reconcile_registry(
    catalogue: list[Library], local: list[Library]
) -> tuple[list[Library], set[str]]:
    """Annotate project copies whose origin record names an accredited sha.

    ``clauz3 install gh:org/repo@<ref>`` (the listing's suggestion) records
    the copy under the pinned source in its ``.clauz3-origin.json``. That file
    is only a claim: anyone can write one beside arbitrary code. So a copy
    whose origin names the registry's accredited full commit sha is labelled
    as such, explicitly unverified, never as accredited. A branch or tag can
    move after accreditation, so it never matches.

    Returns the annotated copies and the catalogue sources they stand in for,
    which the listing may fold into the copy's record. The catalogue itself is
    left whole, so ``gh:org/repo`` dependencies still resolve.

    >>> entry = Library("gh:o/r", "", (), ref="a" * 40, accreditation="accredited")
    >>> copy = Library(f"gh:o/r@{'a' * 40}", "", ("d",), visibility="project")
    >>> local, covered = reconcile_registry([entry], [copy])
    >>> covered
    {'gh:o/r'}
    >>> local[0].accreditation
    'unverified: its origin record names the accredited commit (accredited)'
    >>> branch = Library("gh:o/r", "", (), ref="main", accreditation="accredited")
    >>> on_main = Library("gh:o/r@main", "", ("d",), visibility="project")
    >>> reconcile_registry([branch], [on_main])[1]
    set()
    """
    pinned = {
        f"{lib.source}@{lib.ref}": lib
        for lib in catalogue
        if _FULL_SHA.fullmatch(lib.ref)
    }
    annotated = [
        replace(
            lib,
            ref=pinned[lib.source].ref,
            accreditation="unverified: its origin record names the accredited "
            f"commit ({pinned[lib.source].accreditation})",
        )
        if lib.source in pinned
        else lib
        for lib in local
    ]
    covered = {pinned[lib.source].source for lib in local if lib.source in pinned}
    return annotated, covered


def install_command(library: Library) -> str:
    """The suggested install command, pinned to the registry ref if any.

    >>> install_command(Library("gh:o/r", "", (), ref="abc"))
    'clauz3 install gh:o/r@abc'
    >>> install_command(Library("gh:o/r@abc", "", (), ref="abc"))
    'clauz3 install gh:o/r@abc'
    """
    pinned = library.ref and not library.source.endswith(f"@{library.ref}")
    return f"clauz3 install {library.source}" + (f"@{library.ref}" if pinned else "")


def library_records(
    project: Path,
    query: str = "",
    problems: Mapping[str, str] | None = None,
    *,
    fetch: bool = False,
    setup: Mapping[str, str] | None = None,
) -> list[LibraryRecord]:
    """Search descriptions, names and metadata; report domain presence only.

    ``fetch`` lets the shared registry refresh over the network (see
    :func:`catalog`).

    ``problems`` maps installed domains that cannot be loaded to why
    (:func:`clauz3.libraries.health.library_problems`); discovery itself never
    inspects library code. ``setup`` likewise maps installed domains to why
    they need setup (:func:`clauz3.settings.project_setup_problems`).
    """
    problems = problems or {}
    setup = setup or {}
    installed = installed_domains(project)
    result: list[LibraryRecord] = []
    catalogue = catalog(fetch=fetch)
    local, covered = reconcile_registry(catalogue, installed_libraries(project))
    described = {domain for library in local for domain in library.domains}
    # One record per installed registry library: its copy, with the entry's ref.
    available = [
        lib
        for lib in catalogue
        if not (set(lib.domains) & described) and lib.source not in covered
    ]
    choices = {lib.source: lib for lib in [*available, *global_catalog(), *local]}
    for library in choices.values():
        text = json.dumps(asdict(library)).casefold()
        if not all(term in text for term in query.casefold().split()):
            continue
        record: LibraryRecord = {
            "source": library.source,
            "description": library.description,
            "domains": list(library.domains),
            "dependencies": list(library.dependencies),
            "requirements": list(library.requirements),
            "url": library.url,
            "visibility": library.visibility,
            "installed": bool(library.domains)
            and all(domain in installed for domain in library.domains),
            "install_command": install_command(library),
            "origin": library.origin or library.source,
            "title": library.title or ", ".join(library.domains) or library.source,
            "manifests": list(library.manifests),
            "warnings": list(library.warnings),
            "problems": [problems[d] for d in library.domains if d in problems],
            "setup": [
                f"{d}: {setup[d]}"
                for d in library.domains
                if d in setup and d in installed
            ],
            "ref": library.ref,
            "accreditation": library.accreditation,
        }
        result.append(record)
    return result


def format_libraries(records: list[LibraryRecord]) -> str:
    if not records:
        return "No libraries match. Try clauz3 libraries without a query."
    lines = []
    for record in records:
        status = "project domains present" if record["installed"] else "not installed"
        lines.append(f"{record['source']} [{record['visibility']}; {status}]")
        lines.append(f"  {record['description']}")
        if record["dependencies"]:
            lines.append(f"  Library dependencies: {', '.join(record['dependencies'])}")
        if record["requirements"]:
            lines.append(f"  Runtime requirements: {', '.join(record['requirements'])}")
        if record["url"]:
            lines.append(f"  Source: {record['url']}")
        if record["origin"] != record["source"]:
            lines.append(f"  Stored from: {record['origin']}")
        # .get keeps records built by embedders before these keys existed working.
        if accreditation := record.get("accreditation"):
            lines.append(f"  Registry: {accreditation}")
        lines.append(f"  Install: {record['install_command']}")
        lines.extend(f"  Warning: {warning}" for warning in record["warnings"])
        lines.extend(f"  Problem: {problem}" for problem in record["problems"])
        lines.extend(
            f"  Needs setup (its effects fail until then): {reason}"
            for reason in record.get("setup", [])
        )
    return "\n".join(lines)
