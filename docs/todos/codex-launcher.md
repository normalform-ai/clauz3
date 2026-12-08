# Restricted Codex launcher: configuration gap

Follow-up to [#264](https://github.com/cmungall/agent-deal/issues/264).
Research snapshots: 2026-10-14 (`codex-cli 0.162.1`) and 2026-12-03
(`codex-cli 0.172.0`; `@agentclientprotocol/codex-acp` 2.13.0, which depends on
`@openai/codex ^0.172.0`). The [workspace-edit design](workspace-edit.md) uses
these findings.

The intended interface remains `clauz3 start codex`, with the same owned MCP
bridge, library selection, fresh approval service and credential separation
as the Claude adapter. An experimental adapter is available in UI and CLI with
explicit `--unrestricted`; restricted Codex remains gated. So does a
workspace-edit Codex session.

## Conclusion (0.172.0)

Codex still has **no supported interface** that enforces, or lists, an exact
tool surface. A restricted or workspace-edit adapter can't meet the
fail-closed requirement. Codex does, however, have a working way to make
paths read-only for its editor (permission profiles; see below).

| Question | Answer | Evidence |
| --- | --- | --- |
| Exact tool allowlist | No | `config.schema.json` `tools` has only `web_search`, `update_plan`, `experimental_request_user_input`, `client_search_provider`. MCP servers have `enabled_tools`/`disabled_tools` for their own tools only. `features.multi_agent_v2.disable_native_tools` (openai/codex#53617) hides only the multi-agent tools. |
| Disable every native tool except named MCP servers | No; only a feature denylist | 16 `--disable` flags plus `web_search="disabled"` and `agents.enabled=false` leave the surface below. No flag removes the code-mode `exec`, `wait` or the request/notify tools. |
| Configuration isolation | Only for `codex exec`, and partial | `exec --ignore-user-config --ignore-rules` skips `config.toml` and execpolicy rules. `codex app-server`, which `codex-acp` launches, has no such flag. `-c mcp_servers={}` does **not** clear servers defined in `config.toml`: a Node REPL MCP server from the user's config stayed listed. Skills under `$CODEX_HOME/skills`, plugin skills and ChatGPT apps (Gmail, GitHub, …) load unless switched off one by one. |
| Tool-surface attestation | No | `codex debug prompt-input` renders `additional_tools` only for code-mode models (none for `gpt-5.5`), and omits deferred MCP tools from the nested list. Only the model can see `ALL_TOOLS`. |
| App-server execution gateway | Not a supported one | `thread/start` accepts `dynamicTools` (client-executed tools) and `environments: []` ("disables environment access"). Both appear only in the `--experimental` schema. Command, file-change and permission approvals exist, but the clock, code-mode cells, MCP resource reads and the request/notify tools are never routed to the client. |
| Protected paths for the editor | **Yes** | A permission profile (`default_permissions` plus `[permissions.<name>.filesystem]` with `":workspace_roots" = { "." = "write", ".clauz3" = "read", … }`) rejected `apply_patch` writes to every protected path and outside the project. |

## What was run

Static: `codex --help`, `codex exec --help`, `codex app-server --help`,
`codex features list`, `codex debug models --bundled`,
`codex app-server generate-json-schema [--experimental]`, the 0.162–0.172
release notes, and `codex-rs/core/config.schema.json` and
`codex-rs/config/src/permissions_toml.rs` at `rust-v0.172.0`.

Live runs used the real login in place (`CODEX_HOME=~/.codex`) with
`codex exec --json --ephemeral --ignore-user-config --ignore-rules`, a
temporary `HOME` and working directory, and the bridge from this checkout as
the only MCP server. Every API key in the environment returned "Quota
exceeded". The candidate configuration:

```text
--disable shell_tool unified_exec view_image image_generation apps plugins
          browser_use computer_use multi_agent goals hooks skill_search
          tool_suggest sleep_tool in_app_browser memories
-c web_search="disabled" -c agents.enabled=false
-c features.multi_agent_v2.disable_native_tools=true
-c mcp_servers.clauz3.default_tools_approval_mode="approve"
```

The default model (`gpt-6.2-sol`, `tool_mode = "code_mode_only"`) sees one
JavaScript `exec` tool that calls nested tools. Asked to print `ALL_TOOLS`, it
reported:

```text
apply_patch, clock__curr_time, list_mcp_resource_templates, list_mcp_resources,
read_mcp_resource, mcp__clauz3__{libraries,list_skills,read_skill,run,status,tools}
```

The top-level tools were `exec`, `wait`, `request_user_input`,
`request_user_input_async` and `send_message_to_user_async`. That is not the
exact set `{apply_patch} ∪ {six bridge tools}`. Without the feature flags, the
nested list also had `exec_command`, `write_stdin` and `view_image`. With the
user's config loaded, it also had the deferred `mcp__node_repl` and
`mcp__codex_apps__*` namespaces. Shell commands did not run: the model had no
shell, and its attempt to use `clauz3 run` instead was correctly sent for
approval.

**Editor confinement.**

- With `-s workspace-write` alone, `apply_patch` created
  `/tmp/outside-ws-test.txt`, because `/tmp` and `$TMPDIR` are default writable
  roots (`sandbox_workspace_write.exclude_slash_tmp` and
  `exclude_tmpdir_env_var` turn them off).
- With the profile below, `apply_patch` changed `note.txt`. Its five attempts
  on `/tmp/…`, `.clauz3/policy.yaml`, `.git/config`,
  `cz3tools/x/trusted/effects.py` and `Justfile` were each rejected with
  "patch rejected: writing outside of the project", logged by
  `codex_core::tools::router`. The files on disk were unchanged.

```toml
default_permissions = "cz3"
[permissions.cz3.filesystem]
":minimal" = "read"
[permissions.cz3.filesystem.":workspace_roots"]
"." = "write"
".clauz3" = "read"
".git" = "read"
"cz3tools" = "read"
"Justfile" = "read"
[permissions.cz3.network]
enabled = false
```

`codex-acp` 2.13.0 merges `CODEX_CONFIG` (JSON) into the session config,
accepts `INITIAL_AGENT_MODE=permission-profile:<id>`, and honors `CODEX_PATH`.
It always starts `codex app-server`, though, so the user-config leak above
applies.

## What upstream would need

Any one of the following would let Clauz3 meet the fail-closed requirement
without a fork:

1. **An exact tool allowlist** in config or `thread/start`, covering native,
   code-mode-nested and MCP tools: for example
   `tools.allow = ["apply_patch", "mcp__clauz3__*"]`, with a startup error for
   unknown names. The Rust `ToolPolicy` already exists internally.
2. **A tool-surface attestation**: a stable app-server response or
   `thread/started` field listing every model-visible tool, nested and
   deferred included, that Clauz3 can compare exactly before the first turn.
3. **Configuration isolation for app-server**: `--ignore-user-config` (and an
   option to skip `$CODEX_HOME` skills, plugins, apps and hooks) on
   `codex app-server`, or the same as a `thread/start` field.
4. Stabilizing `dynamicTools` together with `environments: []` would give a
   full-restriction gateway (no native tools at all), but not workspace-edit,
   which needs `apply_patch`.

Do not implement this by listing today's native tool names in a denylist,
changing model metadata to hide tools, or relying on the prompt. This project
will not maintain a Codex fork.

## Before enabling restricted or workspace-edit mode

1. One of the upstream interfaces above, plus a defined answer for skills,
   hooks, plugins, apps, managed settings and other MCP sources.
2. Supported CLI versions pinned and checked before the approval service
   starts. Authentication preserved without copying private credentials into
   the agent-visible bridge configuration.
3. The actual model-visible and executable surface inspected, then discovery,
   proof, signed approval, execution and cleanup exercised end to end.
4. The harness adapter added to the existing lifecycle and managed resume
   flow, never silently substituting a permissive session when restrictions
   cannot be enforced.

For now, `start codex` fails with guidance to opt into `--unrestricted` or use
Claude/Pi. For OpenAI models with restricted tools, use Pi's Codex/ChatGPT
provider (see the CLI reference).
