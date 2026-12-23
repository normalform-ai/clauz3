# Workspace-edit tier: design and per-agent status

Status: **in progress.** The agent-independent protected-path check
(`src/clauz3/sessions/protected.py`) and Claude's tier
(`clauz3 start claude --workspace-edit`, `src/clauz3/sessions/workspace_edit.py`)
and Pi's tier (`clauz3 start pi --workspace-edit`, with the Clauz3-owned
editor in `src/clauz3/sessions/workspace_editor.mjs`) are implemented and
documented under [Workspace edit](../reference/cli.md#workspace-edit). The
browser workspace offers it per conversation and `--embedded` hands hosts a
workspace-edit spec with the exact tools to verify. Research snapshot: 2026-12-03, with
`codex-cli 0.172.0`, `agy 1.5.21` (it auto-updated from 1.5.18 during the work),
Claude Code `2.1.325` and Pi `0.82.1`. See the
[Codex investigation](codex-launcher.md) for the Codex evidence.

Clauz3 has two session tiers today. **Restricted** allows only the six bridge
tools (`run`, `status`, `tools`, `libraries`, `list_skills`, `read_skill`).
**Unrestricted** is opt-in and allows every native tool. The workspace-edit
tier sits between them.

## The promise

A workspace-edit session promises:

> The agent can create and edit files inside the project folder with its own
> editor. It cannot run commands, read or write outside the project, or use any
> tool besides that editor and the six Clauz3 tools. It cannot change Clauz3's
> configuration, the trusted layers, git metadata, or anything else Clauz3 or
> its trusted code reads as trusted. Everything else, and anything that leaves
> this machine, still needs a proof and, where the policy says so, a signed
> approval.

What it does **not** promise:

- The project's files stay as they were. The agent can rewrite or delete any
  unprotected file. Use version control.
- File contents are safe. The agent's edits, and the files it reads, are
  untrusted input. Clauz3 treats them as data the agent controls, the same as
  source code the agent sends to `run`.
- Protection from the build. A file the agent edits can run code later, for
  example a test or a build script. Running it needs a separate step that is
  not part of the session: you, CI, or a proved Clauz3 effect.

## Requirements

### (a) The tool surface fails closed

Startup must fail unless the model-visible tool surface is exactly
`{native edit tool} ∪ {the six bridge tools}`. The check must use a supported
interface:

1. an **exact allowlist** that the runtime enforces, such as Pi's SDK `tools`
   list or Claude Code's `--tools`;
2. an **attestation** from the runtime that lists the tools it actually
   offers, compared exactly against the expected set, such as Antigravity's
   stream-json `init.tools` or Pi's ready file.

A denylist of today's native tool names does not count. Neither does a prompt
that tells the model what not to use, or a debug command that leaves tools out.
Whatever else the runtime loads must also either appear in the attestation or
be shown to be off: user and project configuration, plugins, skills, hooks,
apps, and other MCP servers.

### (b) Protected paths

The agent's editor must not be able to change these paths. If the editor can't
enforce that, Clauz3 must snapshot them at startup and refuse every proof
after a change.

| Path | Why |
| --- | --- |
| `.clauz3/` | installed libraries, policies, approval state |
| `cz3tools/` and legacy `tools/` (all of it, not only `*/trusted/`) | the project root is an import root, so a package `__init__.py` runs when trusted code is imported |
| every module trusted code resolves from the project's import roots | `expand_import_roots` puts `<project>/.clauz3` **and** `<project>` on the import path. A planted `requests.py` at the project root would shadow the real package for a trusted effect |
| `.git/` (hooks, `config`, `core.hooksPath` targets, `info/`) | git runs hooks and filters with the user's authority |
| explicit `--policy` files and `--skills-dir` documents inside the project | they control approval and the instructions the agent gets |
| the runtime's own customization folders: `.agents/`, `.agent/`, `.codex/`, `.claude/`, `.pi/`, `AGENTS.md`, `GEMINI.md`, `CLAUDE.md` | runtimes load hooks, MCP servers and instructions from them. Hooks run commands outside the tool surface |
| `Justfile`, `Makefile`, `.github/`, `.gitlab-ci.yml`, `pyproject.toml`, `uv.lock`, `conftest.py`, `.envrc` | run later by people or CI with more authority. Protect them by default; a project can opt individual files out |

Implemented: the static rows and every top-level module, `__init__` and
symlink are snapshotted, and for the third row the run worker reports the
project files it imported at the approval and execution gates; the bridge
refuses any outside the snapshot. The original analysis:

The third row can't be a fixed list. It has to come from the layer state:
Clauz3 already records the resolved dependency sources of the selected layer
(`layer_state.py`, `profile_source_identity`). The before-proof check should
compare that same set, plus the static rows, against a startup snapshot. It
should refuse with a clear message rather than re-prove against changed
trusted inputs.

The runtime's editor must also refuse paths outside the project, including
paths reached through symlinks and `/tmp`.

### (c) Workspace contents are untrusted

- Clauz3 never reads agent-editable files as configuration. Libraries,
  policies and skill snapshots come from protected locations, or from outside
  the project.
- What the agent learns from files reaches the outside world only through
  `run`. The existing proof and approval apply unchanged.
- The runtime's own network tools (web search, fetch, browser) are not part of
  the surface. The runtime's own model traffic is not an effect Clauz3 governs.

### (d) Docs

The CLI reference states the promise above in plain words, names the protected
paths, and labels the session `workspace-edit` everywhere the UI now says
`restricted` or `unrestricted`. Resume keeps the tier, as it does for Pi's
restriction.

## Per-agent status

### Codex (`codex-cli 0.172.0`, `codex-acp`): (a) not met

Evidence and the full list of gaps are in the
[Codex investigation](codex-launcher.md). In short:

- There is still no exact tool allowlist. Turning off 16 feature flags (a
  denylist) leaves `apply_patch` and the six bridge tools, plus three
  MCP-resource tools, `clock`, and the code-mode `exec`, `wait`,
  `request_user_input`, `request_user_input_async` and
  `send_message_to_user_async`.
- No supported interface lists the full surface. `codex debug prompt-input`
  shows tools only for code-mode models, and omits deferred MCP tools.
- `codex-acp` launches `codex app-server`, which has no `--ignore-user-config`.
  An MCP server from the user's `config.toml` (a Node REPL on this machine)
  survived every override except `exec --ignore-user-config`.
- (b) **is** achievable: a permission profile made `.clauz3`, `.git`,
  `cz3tools` and `Justfile` read-only, and stopped writes outside the project,
  for `apply_patch`. Codex rejected all five attempts.

### Antigravity (`agy 1.5.21`): plausible, not verified

The documented interfaces look like they cover (a):

- **Allowlist.** A custom agent file (`.agents/agents/<name>.md`, selected
  with `--agent <name>`) has a `tools:` list: "Explicit list of tools permitted
  for this subagent". The default is `[]`, and `mainAgent: true` lets it run as
  the main agent.
- **Attestation.** Headless `stream-json` opens with an `init` event whose
  `tools` field holds "Names of all available tools".
- **Protected paths.** Session-only `--settings '{"permissions": {"deny":
  ["write_file(<abs path>)", ...]}}'` adds deny rules without editing the user's
  `settings.json`. Deny takes precedence over Ask and Allow, and headless mode
  turns Ask into a denial.
- **Placement.** The current adapter already runs `agy` in a private temporary
  folder. Keeping that as the working directory, so its `.agents/` holds the
  Clauz3 agent and MCP config, and adding the project with `--add-dir`, would
  keep the project's own `.agents/` out of discovery.

Not verified, because the Antigravity CLI on this machine is signed out. Its
log has said "incomplete GCP onboarding … treating as unauthenticated" since
2026-11-17, and a temporary `HOME` starts a fresh OAuth flow. Before any
implementation, a signed-in run must establish:

1. the exact `init.tools` with `tools: [edit_file]`, including whether MCP
   tools appear, how they are named, and whether `invoke_subagent`,
   `define_subagent`, `send_message`, `ask_permission` or task tools are
   added anyway;
2. whether `init` arrives before the first prompt is read. If it comes only
   with the first turn, the adapter needs a fixed probe turn so it can check
   the tools before any project content reaches the model;
3. that `--add-dir` loads no rules, skills, hooks or MCP servers from the
   project;
4. that the deny rules stop `edit_file`/`write_file` on each protected path
   and outside the project, and that no other native tool runs.

Two isolation gaps remain even if those hold:

- **Global hooks always run.** `~/.gemini/config/hooks.json` is "not read from
  settings.json", and no flag turns hooks off for one session. They run
  commands outside the tool surface. On this machine that is the user's own
  `orca-status` hook. Clauz3 would have to refuse to start while any hook is
  configured, or accept user hooks as trusted and say so.
- **No per-session switch for global skills or plugins.** Their MCP tools
  should show up in `init.tools` and fail the check. Their instructions would
  still be loaded.

### Claude Code: implemented

Implemented as described below. For (a), the TUI has no attestation of its
own, so the launcher runs the session's exact command once in print mode
(`-p --input-format stream-json --output-format stream-json`) against an API
address that refuses connections. Claude emits its `init` event, with the
tools it offers the model and its MCP servers, before the first model
request; the launcher compares that list exactly and kills the probe. Claude
emits `init` only once a turn starts, so the probe sends one fixed message,
which never reaches a model. A fake Messages API test drives the real CLI to
check the deny rules (`tests/test_workspace_edit.py`).

The original analysis:

Claude Code already has the interfaces this tier needs:

- `--tools "Read,Edit,Write"` is an exact built-in allowlist. `Read` is needed
  because `Edit` requires the file to have been read first.
- `--restricted` confines the file tools to the working directories, ignores
  user, project and local settings files, and "lets only a person or the
  configured permission handler approve writes to settings, git and
  tool-configuration files". With `--permission-mode dontAsk` those writes are
  denied.
- `--strict-mcp-config` and an inline `--mcp-config` limit MCP to the bridge.
- `--settings` can add `Edit(...)`/`Write(...)`/`Read(...)` deny rules for the
  rest of the protected set.

This is the same basis today's restricted Claude relies on (`--restricted
--tools ""`), so it meets (a) at the same level of assurance. The terminal TUI
has no tool attestation. The browser path (`claude-agent-acp`) could compare
the tools in the session's init message.

### Pi: implemented with a Clauz3-owned editor

Implemented with the second option below: `restricted_pi.mjs` adds
`read_file`, `write_file` and `edit_file` from `workspace_editor.mjs`, which
resolve every path against the real project and refuse protected paths. The
ready file attests the nine tools.

The original analysis:

The pinned SDK's exact allowlist meets (a): add `edit` and `write` to the six
bridge tools and attest them in the ready file. But this investigation did not
find that Pi's native `edit` and `write` tools confine paths to the project or
honor a deny list (not tested here). The workspace-edit tier for Pi therefore needs either an SDK
hook that checks paths, or a Clauz3-supplied edit tool in `restricted_pi.mjs`.
The second option is no longer the native editor. It is still a clean design,
since Clauz3 then owns the path check.

## Recommendation

1. Implement the agent-independent part first: the protected-path snapshot,
   and the before-proof check in the bridge's `run`, derived from the layer's
   resolved dependency sources plus the static rows above. It is useful to
   every adapter and testable without a model.
2. Ship workspace-edit for Claude (`--restricted --tools "Read,Edit,Write"`
   plus deny rules), then Pi.
3. Antigravity: run the four checks above once the CLI is signed in. Then
   decide about global hooks before writing an adapter.
4. Codex: no adapter. Revisit when Codex exposes an exact tool allowlist or a
   tool-surface attestation, and an app-server option equivalent to
   `--ignore-user-config`.
