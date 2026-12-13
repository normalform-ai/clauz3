"""Operator-reviewed library changes, backed by the existing CLI installer."""

import hashlib
import json
import re
import shutil
import tempfile
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any
from uuid import uuid4

from clauz3.auth import host as auth_host
from clauz3.auth.spec import AuthError, AuthSpec, auth_spec, installed_specs
from clauz3.libraries.discovery import (
    SUPERSEDED,
    Library,
    catalog,
    global_catalog,
    global_library_root,
    installed_domains,
    installed_libraries,
    reconcile_registry,
    superseded_message,
)
from clauz3.libraries.health import library_problems
from clauz3.libraries.install import install_library
from clauz3.libraries.layout import (
    domain_path,
    ensure_project_dir,
    layer_location,
    trusted_dirs,
)
from clauz3.libraries.mock_metadata import MockDeclarations, mock_declarations
from clauz3.libraries.registry import refresh_in_background
from clauz3.sessions.catalogue import snapshot_catalogue
from clauz3.settings import (
    SettingStatus,
    clear_setting,
    declared_setting,
    library_statuses,
    operator_domains,
    save_setting,
    setup_problem,
)


def safe_path(project: Path, domain: str) -> Path:
    if not re.fullmatch(r"[A-Za-z_][\w-]*(/[A-Za-z_][\w-]*)*", domain):
        raise ValueError("Choose an installed library from the list")
    # The copy the project has now (installed under .clauz3/ or a top-level
    # cz3tools/ or tools/), or where a new one would go: .clauz3/cz3tools/.
    # WorkspaceLibraries._target decides where a staged copy is applied.
    return no_symlinks(project, domain_path(project, domain))


def no_symlinks(project: Path, path: Path) -> Path:
    for component in (path, *path.parents):
        if component == project:
            break
        if component.is_symlink():
            raise ValueError("Symbolic links cannot be managed as project libraries")
    return path


def tree_hash(path: Path) -> str:
    digest = hashlib.sha256()
    if not path.exists():
        return "missing"
    for file in sorted(path.rglob("*")):
        if file.is_symlink():
            raise ValueError(
                "Library trees containing symbolic links cannot be changed"
            )
        if "__pycache__" in file.parts or file.suffix == ".pyc":
            continue
        if file.is_file():
            digest.update(str(file.relative_to(path)).encode())
            digest.update(b"\0" + file.read_bytes() + b"\0")
    return digest.hexdigest()


def overlaps(left: str, right: str) -> bool:
    return left == right or left.startswith(right + "/") or right.startswith(left + "/")


class WorkspaceLibraries:
    def __init__(self, project: Path, storage: Path, initial: list[str]) -> None:
        self.project = project.resolve()
        self.storage = storage
        storage.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.preferences = storage / "libraries.json"
        self.selected = initial.copy()
        if self.preferences.exists():
            data = json.loads(self.preferences.read_text())
            if isinstance(data, list) and all(isinstance(d, str) for d in data):
                self.selected = data
        self.busy = False
        #: Consent flows started from the Connect card, by service.
        self.flows: dict[str, auth_host.Flow] = {}
        #: How each service's last Connect-card flow ended.
        self.outcomes: dict[str, str] = {}
        self.review: dict[str, Any] | None = None
        self.staging: tempfile.TemporaryDirectory[str] | None = None

    def sources(self) -> dict[str, Library]:
        # Every catalogue entry stays a key, so a gh:org/repo dependency
        # resolves even when a pinned copy gh:org/repo@<sha> is installed.
        catalogue = catalog()
        local, _ = reconcile_registry(catalogue, installed_libraries(self.project))
        return {lib.source: lib for lib in [*catalogue, *global_catalog(), *local]}

    def installed(self) -> list[str]:
        return sorted(installed_domains(self.project))

    def roots(self, domains: list[str]) -> list[Path]:
        roots = []
        for domain in sorted(set(domains)):
            root = safe_path(self.project, domain) / "trusted"
            if not root.is_dir():
                raise ValueError(
                    f"Library {domain} is not installed. "
                    "Choose libraries for a new conversation."
                )
            if root.is_symlink():
                raise ValueError(
                    "Symbolic links cannot be selected as trusted libraries"
                )
            tree_hash(root.parent)
            roots.append(root)
        return roots

    def fingerprint(self, domains: list[str]) -> str:
        entries = {}
        for root in self.roots(domains):
            entries[str(root)] = tree_hash(root.parent)
            for parent in root.parents:
                if parent == self.project:
                    break
                initializer = parent / "__init__.py"
                if initializer.is_symlink():
                    raise ValueError("Symbolic package initializers cannot be selected")
                if initializer.is_file():
                    entries[str(initializer)] = hashlib.sha256(
                        initializer.read_bytes()
                    ).hexdigest()
        return hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()

    def snapshot(self) -> dict[str, Any]:
        # The page reads the cached registry and never waits on the network;
        # a stale copy is refreshed for the next look, clearing its label.
        refresh_in_background(global_library_root() / "catalog")
        installed = self.installed()
        declarations: dict[str, MockDeclarations] = {}
        for domain in installed:
            try:
                root = safe_path(self.project, domain) / "trusted"
            except ValueError as exc:
                declarations[domain] = {
                    "kind": "unknown",
                    "declared_mock": [],
                    "unmarked": [],
                    "errors": [str(exc)],
                }
            else:
                declarations[domain] = mock_declarations(self.project, [root])
        sources = self.sources()
        manifests = self.manifests()
        # Only operator-installed libraries' settings are shown and can be
        # saved; every known manifest still decides which names are secret.
        operator = operator_domains(self.project)
        settings = library_statuses(
            {d: m for d, m in manifests.items() if d in operator},
            manifests.values(),
        )
        return {
            "catalog": [
                {
                    **asdict(lib),
                    "installed": bool(lib.domains)
                    and all(d in installed for d in lib.domains),
                }
                for lib in sources.values()
            ],
            "installed": installed,
            "problems": library_problems(self.project, installed),
            "mockDeclarations": declarations,
            "connections": self.connections(sources, installed),
            "settings": settings,
            "setup": {
                domain: problem
                for domain, statuses in settings.items()
                if (problem := setup_problem(statuses))
            },
            "selected": self.selected,
            "busy": self.busy,
        }

    def auth_specs(self, sources: dict[str, Library] | None = None) -> list[AuthSpec]:
        return [
            spec
            for lib in (sources or self.sources()).values()
            for manifest in lib.manifests
            if (spec := auth_spec(manifest)) is not None
        ]

    def connections(
        self, sources: dict[str, Library], installed: list[str]
    ) -> dict[str, dict[str, Any]]:
        """Each declared service's connection, for the library cards.

        Only an operator-installed library can be connected (its manifest is
        the one shown); a manifest in the project's own ``cz3tools``, which
        the agent can write, gets a card but no Connect.
        """
        store = auth_host.current().store
        problem: str | None = None
        try:
            connectable = installed_specs(self.project)
        except AuthError as exc:
            # Two installed libraries claim one service: show why on the cards.
            connectable, problem = {}, str(exc)
        result: dict[str, dict[str, Any]] = {}
        for spec in self.auth_specs(sources):
            real = connectable.get(spec.service)
            result[spec.service] = {
                **auth_host.connection_status(real or spec, store),
                "installed": real is not None,
                "pending": spec.service in self.flows,
                "outcome": self.outcomes.get(spec.service),
                **({"problem": problem} if problem else {}),
            }
        return result

    def _installed_spec(self, service: str) -> AuthSpec:
        specs = installed_specs(self.project)
        if service not in specs:
            raise AuthError(
                f"No installed library declares the service {service!r}; "
                "install it with clauz3 install before connecting it"
            )
        return specs[service]

    def connect(self, service: str, scope: str, token: str | None) -> dict[str, Any]:
        """Start consent from the Connect card, or save a pasted token.

        OAuth returns the consent page address for the browser to open; the
        flow finishes on a background thread when the provider redirects to
        the loopback callback, and the next snapshot shows the result.
        """
        spec = self._installed_spec(service)
        host = auth_host.current()
        if host.store.path.resolve().is_relative_to(self.project.resolve()):
            raise AuthError(
                "The credential store must be outside the workspace; "
                "set CLAUZ3_HOME to a directory outside this project"
            )
        if spec.kind == "token":
            if token is None:
                raise AuthError("Paste the access token to connect")
            return {"status": auth_host.save_token(spec, scope, token, host)}
        previous = self.flows.pop(service, None)
        if previous is not None:
            previous.cancel()  # its consent link stops working
        flow = auth_host.start(spec, scope, host)
        self.flows[service] = flow
        self.outcomes.pop(service, None)

        def finish() -> None:
            outcome: str
            try:
                outcome = flow.finish(host.consent_timeout())
            except auth_host.ClientRejected:
                # The provider dropped Clauz3's stored registration; the next
                # Connect registers afresh.
                auth_host.forget_client(spec, host)
                outcome = (
                    "error: the provider no longer recognises Clauz3's "
                    "registration. Press Connect again."
                )
            except Exception as exc:
                # A thread boundary: anything not reported here would leave
                # the card waiting forever, so every failure becomes its
                # outcome (keyring errors, for one, are RuntimeErrors).
                outcome = f"error: {exc}"
            if self.flows.get(service) is flow:
                del self.flows[service]
                self.outcomes[service] = outcome

        threading.Thread(target=finish, daemon=True).start()
        return {"url": flow.url, "grant": flow.grant}

    def disconnect(self, service: str) -> dict[str, Any]:
        result = auth_host.revoke(service)
        return {"revoked": result.removed, "providerError": result.provider_error}

    def manifests(self) -> dict[str, dict[str, Any] | None]:
        """Each library's manifest by domain; the installed copy's wins."""
        return {
            manifest["name"]: manifest
            for library in self.sources().values()
            for manifest in library.manifests
        }

    def set_setting(
        self, domain: str, name: str, value: str | None
    ) -> list[SettingStatus]:
        """Save (or with ``None`` clear) a setting ``domain`` declares.

        Returns the domain's statuses, which never carry a secret's value.
        """
        manifests = self.manifests()
        if domain not in manifests or domain not in operator_domains(self.project):
            raise ValueError(
                "Install this library with clauz3 install (or the Libraries "
                "page) before entering its settings"
            )
        setting = declared_setting(manifests, domain, name)
        if value is None:
            clear_setting(setting)
        else:
            save_setting(setting, value)
        return library_statuses({domain: manifests[domain]}, manifests.values())[domain]

    def dependencies(self, domains: list[str]) -> list[str]:
        chosen = set(domains)
        sources = self.sources()
        # Domain presence alone does not prove provenance. Conservatively include
        # declared dependencies for any catalogue entry matching a selected domain.
        while True:
            previous = chosen.copy()
            for library in sources.values():
                if any(d in chosen for d in library.domains):
                    for source in library.dependencies:
                        if source not in sources:
                            raise ValueError(f"Unknown dependency: {source}")
                        chosen.update(sources[source].domains)
            if chosen == previous:
                return sorted(chosen)

    def select(self, domains: list[str]) -> list[str]:
        selected = self.dependencies(domains)
        self.roots(selected)
        temporary = self.preferences.with_suffix(".tmp")
        temporary.write_text(json.dumps(selected))
        temporary.chmod(0o600)
        temporary.replace(self.preferences)
        self.selected = selected
        return selected

    def usable(self, domains: list[str]) -> list[str]:
        """The installed part of ``domains``, with installed dependencies.

        A domain whose dependencies are not all installed is dropped too, so
        the result never names a missing library.
        """
        installed = set(self.installed())
        kept = [d for d in domains if d in installed]
        while True:
            closed = self.dependencies(kept)
            missing = set(closed) - installed
            if not missing:
                return closed
            kept = [d for d in kept if not missing & set(self.dependencies([d]))]

    def prune(self) -> list[str]:
        """Drop defaults that can no longer be used; return what was dropped.

        A library can disappear outside the Libraries page (deleted by hand,
        or a checkout change), and a default naming it would otherwise break
        every new conversation.
        """
        usable = self.usable(self.selected)
        dropped = sorted(set(self.selected) - set(usable))
        if dropped:
            self.select(usable)
        return dropped

    def inspect(self, source: str) -> dict[str, Any]:
        library = self.sources().get(source)
        if library is None:
            raise ValueError("Choose a library from the catalogue")
        domains = [d for d in library.domains if d in self.installed()]
        return {
            "source": source,
            "api": snapshot_catalogue(self.project, self.roots(domains))["api"],
            "mockDeclarations": mock_declarations(self.project, self.roots(domains)),
        }

    def discard(self) -> None:
        self.review = None
        if self.staging:
            self.staging.cleanup()
            self.staging = None

    def prepare(self, action: str, source: str, domain: str) -> dict[str, Any]:
        self.discard()
        self.staging = tempfile.TemporaryDirectory(
            prefix="install-", dir=ensure_project_dir(self.project)
        )
        stage = Path(self.staging.name)
        requirements: list[str] = []
        warnings: list[str] = []
        if action == "remove":
            if domain not in self.installed():
                raise ValueError("Library is not installed")
            for installed_library in self.sources().values():
                if domain in installed_library.domains:
                    continue
                if all(d in self.installed() for d in installed_library.domains):
                    dependencies = self.dependencies(list(installed_library.domains))
                    if domain in dependencies:
                        raise ValueError(
                            f"Remove {', '.join(installed_library.domains)} first; "
                            f"it depends on {domain}."
                        )
            domains = [domain]
        elif action in {"install", "update"}:
            library = self.sources().get(source)
            if library is None:
                raise ValueError("Choose a library from the catalogue")
            results = install_library(source, into=stage)
            received = {d for result in results for d in result.domains}
            for provided in sorted(received):
                installed = self.installed()
                stale = [d for d in SUPERSEDED.get(provided, ()) if d in installed]
                if stale:
                    raise ValueError(superseded_message(provided, stale))
            domains = sorted(
                d
                for d in received
                if d in results[-1].domains or d not in self.installed()
            )
            warnings = [
                warning
                for result in results
                if any(d in domains for d in result.domains)
                for warning in result.warnings
            ]
            if action == "install" and any(
                safe_path(self.project, d).exists() for d in domains
            ):
                raise ValueError(
                    "A project copy already exists. Review an update instead."
                )
            if action == "update" and not any(
                d in self.installed() for d in library.domains
            ):
                raise ValueError("This library is not installed yet")
            for staged_library in installed_libraries(stage):
                requirements.extend(staged_library.requirements)
            if not requirements:
                requirements.extend(library.requirements)
        else:
            raise ValueError("Unknown library operation")
        for left in domains:
            for right in self.installed():
                if left != right and overlaps(left, right):
                    raise ValueError(
                        f"Cannot replace overlapping library trees: {left} and {right}"
                    )
        targets = {}
        if action != "remove":
            for d in domains:
                targets[d] = self._target(stage, d)
                existing = safe_path(self.project, d)
                if existing.exists() and self.project / targets[d] != existing:
                    self._refuse_split(d, existing, targets[d], domains)
                    warnings.append(
                        f"{d} moves from {existing.relative_to(self.project)} to "
                        f"{targets[d]}; the old copy is kept with the backup."
                    )
        before = {d: tree_hash(safe_path(self.project, d)) for d in domains}
        after = (
            {d: tree_hash(safe_path(stage, d)) for d in domains}
            if action != "remove"
            else {}
        )
        changes = []
        for d in domains:
            old = safe_path(self.project, d)
            new = safe_path(stage, d)

            def files(root: Path) -> dict[str, str]:
                return {
                    str(f.relative_to(root)): hashlib.sha256(f.read_bytes()).hexdigest()
                    for f in root.rglob("*")
                    if f.is_file()
                    and f.suffix != ".pyc"
                    and "__pycache__" not in f.parts
                }

            old_files, new_files = files(old), files(new)
            changes.append(
                {
                    "domain": d,
                    "added": sorted(new_files.keys() - old_files.keys()),
                    "removed": sorted(old_files.keys() - new_files.keys()),
                    "changed": sorted(
                        f
                        for f in old_files.keys() & new_files.keys()
                        if old_files[f] != new_files[f]
                    ),
                }
            )
        preview = (
            snapshot_catalogue(
                stage, [safe_path(stage, d) / "trusted" for d in domains]
            )
            if action != "remove"
            else {"api": [], "source": []}
        )
        self.review = {
            "id": uuid4().hex,
            "action": action,
            "source": source,
            "domains": domains,
            "targets": targets,
            "before": before,
            "after": after,
            "changes": changes,
            "requirements": sorted(set(requirements)),
            "warnings": warnings,
            "manifests": [
                m for lib in installed_libraries(stage) for m in lib.manifests
            ]
            if action != "remove"
            else [],
            "api": preview["api"],
            "sourceCode": preview["source"],
            "mockDeclarations": mock_declarations(
                self.project if action == "remove" else stage,
                [
                    safe_path(self.project if action == "remove" else stage, d)
                    / "trusted"
                    for d in domains
                ],
            ),
        }
        return self.review

    def _refuse_split(
        self, domain: str, existing: Path, target: str, moving: list[str]
    ) -> None:
        """Refuse a move that would leave an org split across both packages.

        ``acme/lims`` moving to ``cz3tools/`` while ``acme/other`` stays under
        ``tools/`` would make both directories provide ``acme``, a layout
        every later run refuses. Domains in the same review (``moving``) move
        together, so they do not stay.
        """
        top = domain.split("/")[0]
        old_tools = existing.parents[len(domain.split("/")) - 1]
        staying = sorted(
            trusted.parent.relative_to(old_tools).as_posix()
            for trusted in trusted_dirs(old_tools)
            if trusted.parent.relative_to(old_tools).as_posix() not in moving
            and trusted.parent.relative_to(old_tools).parts[0] == top
        )
        if staying:
            raise ValueError(
                f"Updating {domain} moves it to {target}, but {', '.join(staying)} "
                f"would stay in {old_tools.relative_to(self.project)}, and two "
                f"directories cannot both provide {top}. Update or remove "
                f"{', '.join(staying)} first."
            )

    def _target(self, stage: Path, domain: str) -> str:
        """Where the staged copy of ``domain`` goes, relative to the project.

        An existing copy is replaced where it is, unless the new one uses the
        other package directory: a legacy library stays under ``tools/``,
        where its own ``tools.<domain>`` imports resolve, and moves to
        ``.clauz3/cz3tools/`` once updated to that layout. A new one goes
        where the installer staged it.
        """
        staged = safe_path(stage, domain)
        existing = safe_path(self.project, domain)
        package, _ = layer_location(staged / "trusted")
        if existing.exists() and layer_location(existing / "trusted")[0] == package:
            return existing.relative_to(self.project).as_posix()
        return staged.relative_to(stage).as_posix()

    def apply(self, identifier: str, active: list[str]) -> dict[str, Any]:
        review = self.review
        if review is None or identifier != review["id"] or self.staging is None:
            raise ValueError("This review has expired. Review the change again.")
        stage = Path(self.staging.name)
        for domain in review["domains"]:
            target = safe_path(self.project, domain)
            if any(overlaps(domain, d) for d in active):
                raise ValueError(
                    "Stop the conversation before changing a library it uses."
                )
            # A copy that appeared where the staged one goes would be replaced
            # without a backup, so it counts as a change after review.
            destination = self.project / review["targets"].get(domain, target)
            appeared = destination != target and destination.exists()
            if tree_hash(target) != review["before"][domain] or appeared:
                raise ValueError(
                    "Project files changed after review. Review the change again."
                )
            if (
                review["action"] != "remove"
                and tree_hash(safe_path(stage, domain)) != review["after"][domain]
            ):
                raise ValueError(
                    "Staged files changed after review. Review the change again."
                )
        # Backups stay on the same filesystem so moves and rollback are atomic.
        backup = ensure_project_dir(self.project) / "library-backups" / review["id"]
        if backup.parent.is_symlink():
            raise ValueError("The backup directory cannot be a symbolic link")
        backup.mkdir(mode=0o700, parents=True)
        moved: list[tuple[Path, Path, bool]] = []
        try:
            for domain in review["domains"]:
                target = safe_path(self.project, domain)
                old = backup / domain
                old.parent.mkdir(parents=True, exist_ok=True)
                existed = target.exists()
                if existed:
                    target.rename(old)
                moved.append((target, old, existed))
                if review["action"] != "remove":
                    destination = no_symlinks(
                        self.project, self.project / review["targets"][domain]
                    )
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    safe_path(stage, domain).rename(destination)
                    # Only after the rename: rollback must never remove a
                    # directory this apply did not create.
                    moved.append((destination, old, False))
            if review["action"] == "remove":
                self.select([d for d in self.selected if d not in review["domains"]])
        except (OSError, ValueError):
            for target, old, existed in reversed(moved):
                if target.exists():
                    shutil.rmtree(target)
                if existed:
                    old.rename(target)
            raise
        result = {
            "domains": review["domains"],
            "backup": str(backup.relative_to(self.project)),
            "action": review["action"],
        }
        self.discard()
        return result
