# Installing Trusted Layers

`clauz3 install` copies a trusted `cz3tools/` layer from a library into your
project's `.clauz3/cz3tools/` directory. It is the quickest way to start a new
project from an existing example: rather than hand-copying
`cz3tools/<domain>/trusted/` directories, point `install` at a source path and it
copies each trusted domain for you.

A *trusted layer* is the `cz3tools/` folder of a clauz3 project — the small
audited modules under `cz3tools/<domain>/trusted/` that the prover trusts (see
[Effect specs](../reference/effect-specs.md)). Everything else (agent-authored programs and
their `@clauz3.guarantee(...)` decorators) is untrusted and proved against this
layer.

!!! note "Signing is still future work"
    `install` accepts local filesystem paths, bundled stdlib tools, and git
    remotes (`gh:org/repo`, full URLs). A signing mechanism that lets a user
    verify the installed layer matches what was attested upstream is still
    future work — see [issue #47](https://github.com/cmungall/agent-deal/issues/47).
    Until then, treat an installed layer as trusted only if you trust its
    source.

## Quickstart

For a new agent session, `clauz3 start claude` offers a default file-work
selection. To browse libraries yourself, use `clauz3 libraries`, or search
with a query such as `clauz3 libraries email`. Discovery reads bundled and
installed manifests, your global store, and cached external metadata; it does
not download or execute libraries. Before an external library's metadata has
been fetched, search by its repository name.

From an empty project directory, install the `email` example's trusted layer:

```bash
clauz3 install /path/to/clauz3/examples/email
```

This copies `examples/email/cz3tools/email/` to `./.clauz3/cz3tools/email/`, giving
you the `send_email` effect and the email contract vocabulary. You can
immediately prove a program against it:

```bash
clauz3 prove --trusted-root .clauz3/cz3tools/email/trusted plan.py
```

The legacy email example has no manifest, so installation prints a non-blocking
warning about unavailable descriptions and setup guidance. Its effects and
contracts remain usable.

## Library metadata and prerequisites

Each new library should provide `cz3tools/<domain>/clauz3.yaml` with its human
description and setup requirements. An optional source-root `clauz3.yaml` with
`kind: package` holds shared prerequisites. Installation preserves the domain
manifest and writes the shared metadata into `.clauz3-package.yaml` beside it.
The Libraries UI and generated skills combine both. Repository-root tests,
examples, and guides remain in the source repository at the recorded revision.

With neither manifest, legacy installation succeeds with a CLI warning and a
Libraries review notice. With domain manifests alone, installation is normal:
there is no warning for omitting the optional package manifest. If a package is
declared, all its domains need manifests. Missing domain manifests in a declared
package, invalid manifests, and conflicting shared requirements are errors
before copying. See [the manifest reference](../reference/library-manifests.md)
for the schema and merge rules.

Installing a library does not install its Python dependencies or external tools,
authorize an account, or run setup instructions. Missing metadata is not evidence
that these prerequisites are unnecessary; consult the source documentation.

### Library settings

Some libraries need values before they can run, such as web_search's search
endpoint. In `clauz3 ui`, open **Libraries** and choose **Settings**: each
installed library lists its settings with their state (set, missing, invalid).
A library with a missing required setting is greyed out as **Needs setup**,
with a link to the field. Enter the value and save; secrets are masked, never
shown again, and can only be replaced or cleared. From a terminal:

```bash
clauz3 settings list
clauz3 settings set web_search CLAUZ3_SEARCH_URL
```

Values are stored on your computer, outside the workspace (`credentials.json`
under `$CLAUZ3_HOME`), and read only by the library's trusted code when an
effect runs. An environment variable of the same name takes precedence. Until
a required setting is set, the agent is told the library is unavailable, so it
does not write a program that would fail. See
[Library settings](../reference/library-manifests.md#library-settings).

## Project layout

Installed libraries live under `.clauz3/`, alongside other clauz3-owned files
(in the same spirit as `.claude/` or `.github/`), so clauz3 does not claim a
generic top-level name in your repository:

```text
my-project/
  .clauz3/
    .gitignore              # generated: caches, staging, backups
    cz3tools/<domain>/
      clauz3.yaml           # domain metadata, when provided
      .clauz3-package.yaml  # generated shared setup, when a package is declared
      .clauz3-origin.json   # source and resolved git revision, when applicable
      trusted/             # installed trusted code (commit the domain directory)
    skills/<domain>/SKILL.md  # with --skills
  cz3tools/<domain>/trusted/   # optional: trusted layers you author yourself
  plan.py
```

Programs import a domain the same way wherever it lives —
`from cz3tools.email.trusted.effects import send_email` — because `.clauz3/` is
always added as an import root ahead of the project directory. `cz3tools` is a
namespace package split across both directories, so clauz3 refuses a layout
where it cannot be: a `cz3tools/__init__.py` in either directory, or the same
domain in both (`install` refuses a library whose domain the project already
authors). Explicit `--import-root` values are used exactly as given: pass
`--import-roots .clauz3 .` to select a project's installed and authored layers
explicitly.

Commit `.clauz3/cz3tools/` with the project: it is the trusted code your proofs
and approvals rely on. The generated `.clauz3/.gitignore` excludes byte-code
caches, install staging, library backups, and the machine-local
`approval-service.json`.

## Source path

The `source` argument may be:

- a bundled stdlib tool, written `stdlib:<name>` (for example
  `stdlib:filesystem`); see [Standard library tools](../reference/stdlib.md),
- a library in your user-wide store, written `global:<domain>`,
- a project directory that contains a `cz3tools/` folder (for example
  `examples/email`),
- a `cz3tools/` folder directly (for example `examples/email/tools`), or
- a git remote — either the `gh:org/repo` shorthand or a full git URL,
  optionally with `@<ref>` appended.

Every `cz3tools/<domain>/` that contains a `trusted/` package is copied, including
org-namespaced domains such as `cz3tools/acme/lims/trusted/`, which install to
`.clauz3/cz3tools/acme/lims/`. A local or git source with several domains installs
all of them. A domain whose directory names are not Python identifiers (such as
`cz3tools/acme-labs/lims/`) cannot be imported, so it is skipped with a warning;
see [Publishing trusted layers](publish-layers.md#repository-layout) for the
full rule. A `global:` selection
copies only the named domain and its declared dependencies.

Declared library dependencies are installed automatically: installing a
library also installs the libraries it lists as dependencies. Existing dependency
directories are preserved, including when `--force` updates the selected
library. Runtime requirements such as `git`, `gh`, or Python packages are
listed by `clauz3 libraries` and installed separately.

stdlib tools are located with `importlib.resources` rather than a filesystem
path, so `stdlib:` sources resolve identically whether `clauz3` runs from a
source checkout or a `pip install`ed wheel.

### Libraries in the old `tools/` layout

Libraries written before the rename to `cz3tools/` keep their domains under
`tools/<domain>/` and import each other as `tools.<domain>.trusted...`.
`clauz3 install` copies such a library byte for byte to
`.clauz3/tools/<domain>/`, where those imports still resolve, and programs can
import it as either `cz3tools.<domain>` or `tools.<domain>`. Trusted source is
never rewritten. The install, the Libraries review, and `clauz3 libraries`
(for a copy in the user-wide store) all warn that the library uses the old
layout: update it to `cz3tools/`, for example by reinstalling it from its
migrated source (`clauz3 install -g <source> --force` replaces the store's
`tools/` copy). An update in the Libraries view replaces a project copy where
it is; when the new version uses the other directory (a legacy library updated
to `cz3tools/`), it moves to `.clauz3/cz3tools/<domain>/`, and the review says
so. The old copy is kept under `.clauz3/library-backups/`.

A source directory may contain only one of `cz3tools/` and `tools/`. A
`tools/` left behind by a migration that holds only `__pycache__` directories
or `*.pyc` files is ignored; otherwise the error lists the files in it.

### Libraries that cannot be loaded

The prover loads every module of every selected library before it checks a
program, so a library that fails to import refuses every program, including
ones that never use it. This fails closed on purpose: the proof, the coverage
and domain policies, and the approval are all for the whole selected layer,
and proving against a layer with one library silently missing would check a
different configuration from the one approved. The refusal names the library,
its file and the cause, for example:

```text
Library slack cannot be loaded: .../.clauz3/cz3tools/slack/trusted/contracts.py:
No module named 'tools'. It imports the old tools.slack package but is installed
under cz3tools/: this library uses the old tools/ layout. ...
```

The same check runs, without executing library code, before any program: the
Libraries view marks the library, `clauz3 libraries` prints a `Problem:` line
(and a `problems` list with `--json`), and a new conversation or `clauz3 ui`
start reports it. Fix or reinstall the library, or deselect it for the
conversation. A library in the old layout that ended up under
`.clauz3/cz3tools/` (as older clauz3 versions did when it was selected in the
Libraries view) is fixed by removing it and installing it again.

### Installing from a git remote

The shorthand and full-URL forms both clone into a content-addressed cache
under `~/.cache/clauz3/sources/<sha>/` and then resolve like a local path.

```bash
# GitHub shorthand
clauz3 install gh:normalform-ai/clauz3-tools-autolabs

# Pin to a tag, branch, or sha
clauz3 install gh:normalform-ai/clauz3-tools-autolabs@v0.3.1
clauz3 install gh:normalform-ai/clauz3-tools-autolabs@abc1234

# Full URL (also accepts @<ref>)
clauz3 install https://github.com/normalform-ai/clauz3-tools-autolabs.git
clauz3 install git@github.com:normalform-ai/clauz3-tools-autolabs.git
```

The cache is keyed by the resolved commit sha, not the source string, so
multiple invocations against the same upstream sha share a single clone.
When a moveable ref (HEAD, a branch, a re-tagged tag) advances upstream,
the next invocation resolves the new sha and creates a fresh cache entry.
Pinning to `@<sha>` therefore hits a stable cache entry forever.

Authentication uses git's existing configuration — SSH key, credential
helper, or `gh auth setup-git`. Private repos work the same way once your
user has access; `clauz3` does not manage credentials itself.

Override the cache location with `CLAUZ3_CACHE` (defaults to `~/.cache/clauz3`).

### Reusing libraries across projects

Install a library once in your user-wide store, then select it into each
project that needs it:

```bash
clauz3 install -g stdlib:filesystem
clauz3 install global:filesystem --into my-project
```

The store defaults to `~/.local/share/clauz3` (or
`$XDG_DATA_HOME/clauz3`); `CLAUZ3_HOME` overrides it. Global libraries appear
in `clauz3 libraries` and the individual-library chooser in
`clauz3 start claude --setup`. Global installation alone does not make a
library available to an agent. Selection creates an independent project copy
under `.clauz3/cz3tools/`,
so later global updates leave existing projects unchanged. Restart a running
session after installing project libraries.

## Options

| Option | Effect |
| --- | --- |
| `--into <dir>` | Destination project root. Defaults to the current directory. |
| `-g`, `--global` | Install in the user-wide store. Mutually exclusive with `--into`. |
| `--force` | Overwrite an existing trusted layer at the destination. Without it, `install` refuses to clobber an existing `.clauz3/cz3tools/<domain>/`. |
| `--skills` | Also generate `.clauz3/skills/<domain>/SKILL.md` for each installed domain. |

```bash
clauz3 install /path/to/clauz3/examples/email --into my-project --skills
```

## Generated skills

With `--skills`, `install` writes one `.clauz3/skills/<domain>/SKILL.md` per
domain. Each file is generated by introspecting the trusted modules: it lists
the available effects and contracts with their signatures and docstring
summaries, plus a short usage block. For the `email` example the generated
skill documents `send_email` and the `only`, `none`, `unique_recipients`,
`at_most`, and related contracts.

These are starting points. Edit the generated `SKILL.md` to match how you want
an agent to use the layer.

## Relation to integration testing

The [integration testing guide](integration-testing.md) builds a temporary user
repo by hand-copying `cz3tools/email/trusted`. `clauz3 install` performs the same
code installation while also copying the rest of `cz3tools/email/` and recording
its provenance. With manifests present, it also preserves domain metadata and
snapshots shared setup:

```bash
clauz3 install examples/email --into "$TMP_REPO"
```
