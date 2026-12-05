"""The trusted roots a program can reach, so a proof loads only those.

Selecting, loading and checking a trusted layer costs CPU time for every root,
and a project commonly selects many libraries while a program uses one or two
(or none: ``def main(): print(3 + 3)``). :func:`reachable_roots` narrows the
operator's root list to the roots that can influence *this* program's proof or
execution. Proof, approval coverage and execution all use the narrowed list;
the approval request still names the full, operator-authorized list.

Why skipping a root cannot change a conclusion. A program reaches trusted code
only through its imports, which :mod:`clauz3.imports_policy` already confines
to ``clauz3``, the stdlib allowlist, operator extras and the trusted prefixes.
So a root is kept when any of these hold:

* the program, or a module the program transitively imports, imports it
  (statically: every ``import``/``from`` in every file of a kept root, and in
  helper modules and parent-package initializers found under the import roots);
* a kept root names one of its effects by string (``effect("send_email")``):
  relations address effects by bare name, without a Python import;
* it has a ``policy.py``: a required contract can be triggered by an
  unresolved call (``DYNAMIC_CALL`` activates every policy) and its
  ``when_used`` names effects by string, so policies always load, together
  with every root defining an effect named by a string in a policy;
* it registers a solver model (``clauz3.solver``/``register``): models are
  looked up by the callee's qualified name, so a model registered for, say,
  ``builtins.len`` changes every program's proof, imported or not;
* it cannot be named as a dotted package under an import root, so its modules
  cannot be matched against imports at all, or it does not exist (loading it
  reports the error).

A module outside every root that a root imports (a plugin or shared-rules
module under the import roots) counts as part of that root: its imports,
string effect names and registrations are the root's.

A skipped root's modules are never imported, so none of its contracts,
relations or registrations exist for the proof or the run. The remaining
difference is configuration checking: a defect confined to a skipped root (a
broken import, an effect name duplicated between two unused roots) no longer
refuses a program that cannot reach it. That is deliberate. The limits of the
static scan fail closed: an effect named by a computed string
(``effect(prefix + "_call")``) in an otherwise unused root is not a known
effect, so the guarantee is refused as unsupported; trusted code that imports
another layer under a computed name (``importlib.import_module``) must import
what it uses statically. Narrowing only ever removes facts, never adds them.
"""

import ast
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from clauz3.imports_policy import build_policy
from clauz3.libraries.layout import alternate_tools_module

#: Names that register a solver model process-wide when a module calls them.
_REGISTRATION_NAMES = frozenset({"solver", "register"})


@dataclass
class _Scan:
    """What one file or root can pull into a proof."""

    imports: set[str] = field(default_factory=set)
    effect_names: set[str] = field(default_factory=set)
    defined_effects: set[str] = field(default_factory=set)
    always: bool = False


def reachable_roots(
    source: str,
    *,
    trusted_roots: Iterable[Path],
    import_roots: Iterable[Path],
) -> list[Path]:
    """The subsequence of ``trusted_roots`` that ``source`` can reach.

    Returns the roots in their original order. When narrowing would change
    which of the program's imports the import policy allows (the legacy
    ``tools`` alias depends on the whole root list), every root is returned.
    Operator extras (``--allow-import``) are allowed identically with or
    without narrowing, so they never decide that comparison.
    """

    roots = [Path(root) for root in trusted_roots]
    paths = [Path(path).resolve() for path in import_roots]
    resolved = [root.resolve() for root in roots]
    prefixes = [_prefixes(root, paths) for root in resolved]
    scans = [_scan_root(root, paths, resolved) for root in resolved]
    program = _scan_source(ast.parse(source), package=None)
    # Modules outside every root that the program itself can import.
    direct = _helpers(program.imports, paths, resolved)

    selected = {i for i, scan in enumerate(scans) if scan.always or not prefixes[i]}
    pending = set(direct.imports)
    seen_names: set[str] = set()
    scanned_roots: set[int] = set()
    while True:
        while pending or selected - scanned_roots:
            for i in selected - scanned_roots:
                scanned_roots.add(i)
                pending |= scans[i].imports
            while pending:
                name = pending.pop()
                if name in seen_names:
                    continue
                seen_names.add(name)
                selected |= {
                    i
                    for i, names in enumerate(prefixes)
                    if any(_touches(name, prefix) for prefix in names)
                }
        defined = set().union(*(scans[i].defined_effects for i in selected))
        wanted = (
            set().union(direct.effect_names, *(scans[i].effect_names for i in selected))
            - defined
        )
        providers = {
            i
            for i, scan in enumerate(scans)
            if i not in selected and scan.defined_effects & wanted
        }
        if not providers:
            break
        selected |= providers
    narrowed = [root for i, root in enumerate(roots) if i in selected]
    if len(narrowed) == len(roots):
        return roots
    full = build_policy(trusted_roots=roots, import_roots=paths)
    narrow = build_policy(trusted_roots=narrowed, import_roots=paths)
    if any(full.is_allowed(n) != narrow.is_allowed(n) for n in program.imports):
        return roots
    return narrowed


def _touches(name: str, prefix: str) -> bool:
    """Whether importing ``name`` can import a module of package ``prefix``.

    >>> _touches("cz3tools.git.trusted.effects", "cz3tools.git.trusted")
    True
    >>> _touches("cz3tools.git", "cz3tools.git.trusted")
    True
    >>> _touches("cz3tools.gh.trusted", "cz3tools.git.trusted")
    False
    >>> _touches("cz3tools.git.trustedness", "cz3tools.git.trusted")
    False
    """
    return (
        name == prefix or name.startswith(prefix + ".") or prefix.startswith(name + ".")
    )


def _prefixes(root: Path, paths: list[Path]) -> tuple[str, ...]:
    """Dotted names under which ``root``'s modules can be imported."""
    for base in paths:
        if not root.is_relative_to(base):
            continue
        parts = root.relative_to(base).parts
        if parts and all(part.isidentifier() for part in parts):
            prefix = ".".join(parts)
            alternate = alternate_tools_module(prefix)
            return (prefix,) if alternate is None else (prefix, alternate)
    return ()


def _package_of(path: Path, paths: list[Path]) -> str | None:
    """The package a file's relative imports resolve against, if nameable."""
    for base in paths:
        if not path.is_relative_to(base):
            continue
        # ``pkg/__init__.py`` and ``pkg/mod.py`` both resolve against ``pkg``.
        parts = path.relative_to(base).parts[:-1]
        if all(part.isidentifier() for part in parts):
            return ".".join(parts)
    return None


def _module_files(name: str, paths: list[Path]) -> Iterator[tuple[Path, str]]:
    """Source files that importing ``name`` runs, with their packages.

    Includes every parent package's ``__init__.py``. Names that resolve
    nowhere under the import roots (the stdlib, ``clauz3``, third-party
    packages) yield nothing.
    """
    parts = name.split(".")
    for depth in range(1, len(parts) + 1):
        dotted = parts[:depth]
        for base in paths:
            package = base.joinpath(*dotted)
            initializer = package / "__init__.py"
            if initializer.is_file():
                yield initializer.resolve(), ".".join(dotted)
            module = package.with_suffix(".py")
            if module.is_file():
                yield module.resolve(), ".".join(dotted[:-1])


def _scan_root(root: Path, paths: list[Path], roots: list[Path]) -> _Scan:
    """Everything one root's files, and the helpers they import, can pull in.

    Helpers are modules outside every trusted root (a project's plugin or
    shared-rules module). Importing the root imports them, so a registration
    or a string effect name there counts as the root's own.
    """
    from clauz3.policy import _effect_definitions

    scan = _Scan()
    if not root.is_dir():
        # Keep it: loading a missing root reports the configuration error.
        scan.always = True
        return scan
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        found = _scan_source(tree, package=_package_of(path.resolve(), paths))
        scan.imports |= found.imports
        scan.effect_names |= found.effect_names
        scan.always |= found.always
        if path.name == "policy.py" and path.parent == root:
            scan.always = True
            scan.effect_names |= {
                node.value
                for node in ast.walk(tree)
                if isinstance(node, ast.Constant) and isinstance(node.value, str)
            }
    helpers = _helpers(scan.imports, paths, roots)
    scan.imports |= helpers.imports
    scan.effect_names |= helpers.effect_names
    scan.always |= helpers.always
    scan.defined_effects = {node.name for node, _, _ in _effect_definitions([root])}
    return scan


def _helpers(names: Iterable[str], paths: list[Path], roots: list[Path]) -> _Scan:
    """The transitive closure of ``names`` through modules outside ``roots``.

    The result's imports are every module name reached, ``names`` included.
    Files inside a trusted root are left to that root's own scan.
    """
    scan = _Scan()
    pending = set(names)
    seen: set[Path] = set()
    while pending:
        name = pending.pop()
        if name in scan.imports:
            continue
        scan.imports.add(name)
        for path, package in _module_files(name, paths):
            if path in seen or any(path.is_relative_to(root) for root in roots):
                continue
            seen.add(path)
            found = _scan_source(
                ast.parse(path.read_text(), filename=str(path)), package=package
            )
            pending |= found.imports
            scan.effect_names |= found.effect_names
            scan.always |= found.always
    return scan


def _scan_source(tree: ast.Module, *, package: str | None) -> _Scan:
    """Imports, string effect targets and registrations in one module.

    >>> scan = _scan_source(
    ...     ast.parse(
    ...         "import a.b\\nfrom c import d\\nfrom . import e\\n"
    ...         "X = effect('send', f)\\n"
    ...     ),
    ...     package="pkg.sub",
    ... )
    >>> sorted(scan.imports)
    ['a.b', 'c', 'c.d', 'pkg.sub', 'pkg.sub.e']
    >>> sorted(scan.effect_names), scan.always
    (['send'], False)
    >>> _scan_source(ast.parse("@clauz3.solver('builtins.len')\\ndef m(): pass"),
    ...              package=None).always
    True
    """
    scan = _Scan()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            scan.imports |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = _absolute(node, package)
            if base is None:
                # An unresolvable relative import: keep everything reachable.
                scan.always = True
                continue
            if base:
                scan.imports.add(base)
            scan.imports |= {
                f"{base}.{alias.name}" if base else alias.name
                for alias in node.names
                if alias.name != "*"
            }
            if any(alias.name in _REGISTRATION_NAMES for alias in node.names):
                scan.always = True
        elif _called_name(node) in _REGISTRATION_NAMES:
            scan.always = True
        elif isinstance(node, ast.Call) and _called_name(node.func) == "effect":
            scan.effect_names |= {
                arg.value
                for arg in node.args
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
            }
    return scan


def _absolute(node: ast.ImportFrom, package: str | None) -> str | None:
    if not node.level:
        return node.module or ""
    if package is None:
        return None
    parts = package.split(".") if package else []
    if node.level - 1 > len(parts):
        return None
    base = parts[: len(parts) - (node.level - 1)]
    if node.module:
        base.append(node.module)
    return ".".join(base)


def _called_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None
