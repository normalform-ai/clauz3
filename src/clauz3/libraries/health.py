"""Whether an installed library's trusted layer can be loaded, and how to say not.

The prover imports every module of every selected library before it checks a
program, so one library that cannot be imported refuses every program, even
one that never uses it. That is deliberate (the proof is against the whole
selected layer, which is what an approval authorizes), so the refusal and
these checks name the library, its file and the fix instead.

:func:`layer_problem` finds the common causes without running library code: a
syntax error, or a top-level import that Python's own import system cannot
find. The Libraries view, ``clauz3 libraries`` and session start use it to
report a broken library before a program is refused because of it.
"""

import ast
from collections.abc import Iterable, Sequence
from importlib.util import find_spec, resolve_name
from pathlib import Path

from clauz3.interp.import_bindings import (
    finds_top_level,
    require_python_importable,
)
from clauz3.libraries.layout import (
    LEGACY_TOOLS_PACKAGE,
    TOOLS_PACKAGE,
    TOOLS_PACKAGES,
    domain_path,
    layer_location,
    project_dir,
)


def broken_library_message(trusted_root: Path, path: Path, error: Exception) -> str:
    """Name the library that cannot be loaded, the file, the cause and the fix.

    >>> root = Path("/p/.clauz3/cz3tools/slack/trusted")
    >>> error = ModuleNotFoundError("No module named 'tools'", name="tools")
    >>> print(broken_library_message(root, root / "effects.py", error))
    ... # doctest: +NORMALIZE_WHITESPACE
    Library slack cannot be loaded: /p/.clauz3/cz3tools/slack/trusted/effects.py:
    No module named 'tools'. It imports the old tools.slack package but is
    installed under cz3tools/: this library uses the old tools/ layout. Update
    it, e.g. reinstall it from its source. Programs are checked against every
    selected library, so each one is refused until slack is fixed or
    deselected (in the Libraries view, or by leaving out its trusted root).
    """
    package, domain = layer_location(trusted_root)
    missing = getattr(error, "name", None) or ""
    top = missing.partition(".")[0]
    if (
        isinstance(error, ModuleNotFoundError)
        and package == TOOLS_PACKAGE
        and top == LEGACY_TOOLS_PACKAGE
    ):
        fix = (
            f"It imports the old {LEGACY_TOOLS_PACKAGE}.{domain.replace('/', '.')} "
            f"package but is installed under {TOOLS_PACKAGE}/: this library uses "
            f"the old {LEGACY_TOOLS_PACKAGE}/ layout. Update it, e.g. reinstall it "
            "from its source."
        )
    elif isinstance(error, ModuleNotFoundError) and top and top not in TOOLS_PACKAGES:
        fix = (
            f"It needs the Python package that provides {top!r}, which is not "
            "installed where clauz3 runs; install it (see the library's setup "
            "requirements)."
        )
    else:
        fix = "Fix or update it, e.g. reinstall it from its source."
    return (
        f"Library {domain} cannot be loaded: {path}: {error}. {fix} Programs are "
        f"checked against every selected library, so each one is refused until "
        f"{domain} is fixed or deselected (in the Libraries view, or by leaving "
        "out its trusted root)."
    )


def layer_problem(trusted_root: Path, import_roots: Sequence[Path]) -> str | None:
    """Why ``trusted_root`` cannot be imported, or None if no cause is found.

    Every module must parse, and its top-level imports must resolve the way
    Python resolves them when the prover loads the layer. Nothing is executed,
    so a failure raised while a module runs is still reported only by the
    prover. Imports inside functions or conditionals are not checked: they do
    not run when the layer loads.
    """
    package, domain = layer_location(trusted_root)
    prefix = [*([package] if package else []), *domain.split("/")]
    for path in sorted(trusted_root.rglob("*.py")):
        if "__pycache__" in path.parts or not path.is_file():
            continue
        parts = path.relative_to(trusted_root.parent).with_suffix("").parts
        module = ".".join([*prefix, *parts]).removesuffix(".__init__")
        within = module if path.name == "__init__.py" else module.rpartition(".")[0]
        try:
            tree = ast.parse(path.read_bytes(), filename=str(path))
            for name in _top_level_imports(tree, within):
                _require_importable(name, import_roots)
        # What loading the module would raise, reported instead: an unreadable
        # file (OSError), null bytes (ValueError), bad syntax or a missing import.
        except (OSError, ValueError, SyntaxError, ImportError) as exc:
            return broken_library_message(trusted_root, path, exc)
    return None


def library_problems(project: Path, domains: Iterable[str]) -> dict[str, str]:
    """The installed ``domains`` of ``project`` that cannot be loaded, by domain."""
    # The roots expand_import_roots would give, without its layout check: a
    # clashing layout is reported where it blocks use (selecting libraries,
    # session start), and must not stop the listing that lets you fix it.
    import_roots = [project_dir(project), project]
    problems = {}
    for domain in domains:
        root = domain_path(project, domain) / "trusted"
        if root.is_dir() and (problem := layer_problem(root, import_roots)):
            problems[domain] = problem
    return problems


def _require_importable(name: str, import_roots: Sequence[Path]) -> None:
    """Raise ``ModuleNotFoundError`` unless loading the layer can import ``name``.

    Trusted layers are searched without the ``cz3tools``/``tools`` alias. Any
    other module is looked up by its top-level name, on the import roots ahead
    of ``sys.path`` (as the prover loads the layer) and then with Python's own
    finders, including import hooks such as editable installs. Looking up a
    top-level name runs no module code.

    >>> _require_importable("os.path", [])
    >>> _require_importable("not_a_real_module_anywhere.sub", [])
    Traceback (most recent call last):
    ...
    ModuleNotFoundError: No module named 'not_a_real_module_anywhere'
    """
    top = name.partition(".")[0]
    if top in TOOLS_PACKAGES:
        require_python_importable(name, import_roots)
    elif not finds_top_level(top, import_roots) and find_spec(top) is None:
        raise ModuleNotFoundError(f"No module named {top!r}", name=top)


def _top_level_imports(tree: ast.Module, package: str) -> list[str]:
    """Absolute names of the modules ``tree`` imports when it is loaded.

    >>> tree = ast.parse("import os.path\\nfrom . import client\\nfrom .x import y")
    >>> _top_level_imports(tree, "cz3tools.slack.trusted")
    ['os.path', 'cz3tools.slack.trusted', 'cz3tools.slack.trusted.x']
    """
    names: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            relative = "." * node.level + (node.module or "")
            names.append(resolve_name(relative, package) if node.level else relative)
    return names
