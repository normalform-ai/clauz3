# CLI reference

The `clauz3` command is the single entry point for the prover, the approval
service, the runner, and the trusted-layer installer. This page lists the
subcommands and their flags. Run `clauz3 <subcommand> --help` for the
authoritative output from your installed version.

## `clauz3`

```
clauz3 [--version] {ui,start,resume,login-url,prove,run,tools,libraries,mock-approval-service,approval-service,approval-keygen,policy-check,policy-compile,install,test,lint,config} ...
```

Static contract proofs for agent-authored Python.

## `clauz3 ui`

Open chat, proof progress, and approvals together in a local browser workspace:

```bash
# Requires Node.js 22+ and an authenticated Claude installation.
npm install -g @agentclientprotocol/claude-agent-acp@0.89.1
clauz3 ui claude
# `clauz3 ui` also defaults to Claude.
```

Start the bundled email approvals tutorial without cloning the repository:

```bash
uvx clauz3 ui --tutorial
```

The top-left workspace picker lists recent folders and **Tutorials → Email
approvals**. **Open folder** accepts an existing absolute path. By default the
UI starts in the launch directory, even when another workspace was used last.
The tutorial has its own persistent workspace and optional reset; it needs no
email credentials. Your agent still needs its usual runtime and authentication.
Tutorials require restricted mode. See the [walkthrough](../quickstarts/mock-email.md).

Switching stops the previous agent; active work requires **Stop and switch**.
History, file browsing, libraries, and approval profiles follow the selected
workspace. Explicit `--policy` files and `--skills-dir` documents belong to the
launch workspace: both are restored when returning there and do not follow you into other
workspaces. Other workspaces use their
own remembered approval profiles. Only one workspace runs in each UI process.

Other coding tools are available in both frontends:

```bash
clauz3 ui codex --unrestricted
clauz3 start codex --unrestricted
clauz3 ui agy --unrestricted
clauz3 start opencode --unrestricted --model PROVIDER/MODEL
clauz3 ui pi
clauz3 start pi
```

| Agent | Optional runtime | Authentication |
| --- | --- | --- |
| `claude` | UI: `npm install -g @agentclientprotocol/claude-agent-acp@0.89.1`; terminal: Claude Code | Sign in with Claude Code. |
| `codex` | `npm install -g @agentclientprotocol/codex-acp@2.2.2` | Existing Codex/ChatGPT login, or the adapter's supported API-key environment. |
| `agy` | [Antigravity CLI](https://antigravity.google/download) | Sign in with `agy`; permit the Clauz3 MCP tools as described below. |
| `opencode` | `npm install -g opencode-ai` | `opencode auth login`, or a configured provider key; select a usable `--model provider/model`. |
| `pi` | `npm install -g @earendil-works/pi-coding-agent@0.82.1` | Sign in using Pi's `/login`; OAuth and literal API keys are reused. |

Only install the runtime you use. These are optional external executables;
Clauz3 does **not** add provider SDKs to its Python dependencies or install npm
packages automatically. Codex's ACP package carries its compatible SDK/runtime.
Restricted Pi uses the installed runtime's supported SDK and a packaged Clauz3
MCP client; unrestricted Pi uses RPC and a Clauz3 extension. Antigravity uses
stream-json. No separate Pi or Antigravity ACP wrapper is required.

Codex, Antigravity, and OpenCode currently require `--unrestricted`. Their native tools,
loaded user configuration, and extensions have **not** been verified as a
Clauz3 confinement boundary. Native effects may bypass proofs and approval.
Clauz3 `run` still requires its proof and signed approval. No provider receives
the approval signing key or decision credential. Unexpected native ACP
permission requests are denied, not automatically approved; Codex's correlated
requests for the six Clauz3 MCP tools receive single-call permission only.

**Restricted Pi:** the reviewed SDK version is pinned, and startup rejects any
other version. Its exact tool allowlist contains only the six Clauz3 bridge
tools; native read, shell, edit, write, and additional tools are not executable.
An empty resource loader disables global/project extensions, packages, context
files, prompt templates, and native skills. Clauz3 supplies its selected skill
documents through the bridge. Settings are constructed in memory, copying only
`defaultProvider` and `defaultModel` from Pi's global settings; `--model
provider/model` overrides these. Custom model definitions and remote model
catalog loading are disabled. OAuth credentials remain in Pi's existing auth
file; credential shell commands are refused. Node preload hooks and provider
endpoint overrides are not inherited. Sessions resume with the same restriction;
changing between restricted and unrestricted Pi requires a new conversation.
This confines agent tools, rather than sandboxing the trusted Pi SDK process.

**Codex:** as of `codex-cli 0.172.0`, neither the CLI, `codex-acp`, the SDK
nor the app-server offers an exact tool allowlist or a list of the tools the
model can see. Feature flags can turn off the shell and most native tools, but
code-mode, request and MCP-resource tools remain. `codex app-server` also
loads MCP servers from the user's `config.toml`, and an override can't remove
them. Sandbox and approval controls alone do not establish this boundary.
Clauz3 does not build or maintain a patched Codex runtime; see the
[integration investigation](../todos/codex-launcher.md).
For OpenAI models with restricted tools today, Pi also supports a Codex/ChatGPT
provider: sign in through Pi's `/login`, then use, for example,
`clauz3 ui pi --model openai-codex/gpt-5.4`. This uses Pi as the agent harness
and Pi's own saved OAuth credentials, rather than the Codex CLI session.

**Workspace-edit tier (planned):** a middle tier that allows only the
runtime's own file editor inside the project, plus the six Clauz3 tools. It
does not ship yet for any agent. The [design](../todos/workspace-edit.md)
states the promise, the protected paths (`.clauz3/`, `cz3tools/`, `.git/`,
policies, runtime customization folders, build and CI files, and every module
trusted code imports from the project), and the status for each agent. Claude
and Pi have the interfaces it needs. Codex does not. Antigravity's documented
interfaces look sufficient but have not been verified.

The agent selector beside **Send** chooses the provider before the first
message; changing it replaces the empty conversation with one for that provider,
and it is fixed once the conversation has messages. **New conversation** starts
with the current provider. Saved chats retain their own provider and
model. The UI identifies unrestricted mode throughout the session. A restricted
server cannot resume an unrestricted chat; its transcript remains readable.
Use `--model` at launch to override the selected provider's model. A provider
switch starts with that provider's default model instead of carrying a model
name from another provider.

Claude's browser integration is always restricted: `clauz3 ui claude
--unrestricted` is rejected, and Claude is disabled in the provider selector
of an unrestricted workspace. Start a separate `clauz3 ui claude` workspace
for restricted Claude, or use `clauz3 start claude --unrestricted` for native
Claude terminal tools.

`--remote` starts remote control so a phone on the same network can sign in
by QR code and approve; `--no-qr` keeps the code out of the terminal. It is
off by default and can also be started from the workspace's **Remote control**
sheet. `--tailscale` starts it over HTTPS on your tailnet instead, through one
`tailscale serve` entry that stopping removes; it refuses unless Tailscale is
installed and logged in. See [Approve from your phone](../how-to/remote-control.md).
`--remote` cannot be combined with `--host`.

Antigravity's headless permissions need these entries in `permissions.allow`
in `~/.gemini/antigravity-cli/settings.json` (merge with existing settings):

```json
{
  "permissions": {
    "allow": [
      "mcp(clauz3/run)", "mcp(clauz3/status)", "mcp(clauz3/tools)",
      "mcp(clauz3/libraries)", "mcp(clauz3/list_skills)", "mcp(clauz3/read_skill)"
    ]
  }
}
```

Clauz3 does not edit this user-wide file. Denials are reported with setup
instructions. (Antigravity 1.5.21 also accepts session-only
`--settings`, which could carry these rules instead; the adapter does not use
it yet.) Antigravity has no invocation-local MCP flag, so its subprocess
runs in a private temporary workspace containing the bridge configuration;
the bridge executes against the original project and selected libraries.
Use Clauz3 tools for project access. Existing OAuth credentials remain in their
normal location. Temporary bridge configuration is removed on normal exit.

Run from the project directory. The command uses the same selected skill
snapshots, approval policies, and remembered approval profile as `clauz3 start`.
Library setup happens in the browser; an empty folder or `--setup` opens
**Libraries** directly. Supported flags are `--setup`, `--skills-dir` (repeatable),
`--policy`, `--model`, `--prompt`, `--host`, `--port`, `--allowed-host` (repeatable, or `$CLAUZ3_ALLOWED_HOSTS`), `--browser-url` (or `$CLAUZ3_BROWSER_URL`), `--max-sessions` (the most agent sessions, the browser's and those chat bridges open, running at once; default 4), `--unrestricted`, `--no-browser` and `--approver-key-fd`. The sign-in key is
never printed: `--no-browser` skips opening the browser, and you sign in later
with [`clauz3 login-url`](#clauz3-login-url). By default the server binds only to
`127.0.0.1`. Press Ctrl-C in the terminal to stop it.

Each start creates a new sign-in key, so browser tabs opened before a restart
are signed out: they replace the conversation with a message saying so, and
pending approvals cannot be decided from them. Run
[`clauz3 login-url`](#clauz3-login-url) to open the current link in your browser.

The workspace shows streaming answers, tool input/output, plans, and action
cards with actual runner phases. Each approval card includes guarantees,
coverage, source, proofs, and approve/reject controls. Remembered decisions
use the existing independently verified approval profile. Follow the sidebar
link to manage that profile; returning to the conversation restores it.

**Libraries** lists bundled, curated, and configured global sources. Review
files, implementations, contracts, and setup requirements before confirming an
install, update, or removal. Save a selection and start a new conversation to
use it; required library dependencies are included automatically. Changes never
alter a running conversation's selection. Stop a conversation before updating
or removing libraries it uses. Previous copies are kept under
`.clauz3/library-backups/`. External runtime dependencies and authentication
still need the setup shown in the review.

One agent conversation and one connected browser tab are active at a time.
A second tab offers **Use here**, which moves the workspace to that tab; the
first tab then offers **Use here** to take it back. Reloads preserve the
running agent. **New conversation** saves the previous
chat, and the sidebar lets you search, rename, and reopen earlier conversations.
Selecting a chat resumes its saved agent context and library selection with
fresh submission credentials. If those library files have changed, its transcript
remains available; start a new conversation to use the changed tools.
Messages sent while the agent is working queue up, one turn each, and show as
dimmed bubbles you can cancel or edit until they run. Queued messages are saved
with the conversation. **Stop** terminates the agent and workers; completed
effects are not undone. Stop keeps the queue and offers **Also clear N queued
messages**. When you reopen a conversation that still has queued messages, or
a turn fails with an agent error, they wait until you press **Send N queued
messages** or send another message. Wait or stop before switching an active
task.

Chat history survives server restarts in `conversations.sqlite` under the
user-wide Clauz3 store (`CLAUZ3_HOME`, otherwise `$XDG_DATA_HOME/clauz3` or
`~/.local/share/clauz3`). Unsent drafts stay in the browser tab, separately for
each conversation. The service reopens the most recently updated chat at startup.
The approval profile and decision history use the matching workspace design,
including the standalone service's `/ui/profile` page. CLI `clauz3 resume`
continues to use its separate managed-session records.

The Claude adapter is pinned to the reviewed `0.89.1` release. Unknown releases
are refused before starting the service. This adapter check is separate from
the Claude CLI version requirement for `clauz3 start` below; the workspace does
not expose the terminal's native operator commands. The host supplies an empty native
tool set, only the six Clauz3 MCP tools, strict MCP configuration, empty settings
sources, and disabled hooks, plugins, connectors, and slash commands. Unexpected
ACP permission requests are refused: they cannot replace signed Clauz3 approval.
The browser cannot select an executable, working directory, additional MCP
servers, or SDK options. In restricted Claude mode, this is harness confinement rather
than an OS sandbox against other processes running as the same user.

Text prompts are supported. Attachments, agent slash commands, model switching
during a conversation, concurrent agent conversations, and remote hosting are not
supported. See [workspace architecture](../development/workspace-ui.md)
for the implementation and verification commands.

### Stopping the workspace

Press Ctrl-C in the terminal that ran `clauz3 ui`, or send it SIGTERM; both
stop the agent and the approval service. A workspace started in the background
(`clauz3 ui &` or `nohup clauz3 ui &`) is not the terminal's foreground job,
and a non-interactive shell starts it with SIGINT ignored, so Ctrl-C cannot
reach it. Its ready message says so and prints its process id; stop it with
`kill <pid>`.

### Chat bridges

`CLAUZ3_BRIDGES` names the [chat bridges](../how-to/chat-bridges.md) the
workspace service starts, so the operator can also prompt the agent and decide
approvals from another app. Clauz3 ships the `terminal` bridge, which needs no
tokens:

```bash
CLAUZ3_BRIDGES=terminal clauz3 ui
```

Type a prompt in the terminal that ran `clauz3 ui` to send it to the agent;
`/help` lists the commands, such as `/approve <id>`, `/reject <id>` and
`/quit`. The terminal shows only the turns started from it. It runs only when
`clauz3 ui` is the terminal's foreground job, and offers one-off decisions;
Approve and remember stays in the browser. `clauz3 ui` itself reads the
terminal and relays lines to the bridge, so Ctrl-Z or `bg` gives the shell its
input back, and `fg` resumes the bridge. A prompt typed while the agent is busy
is queued, and the terminal prints its position. If the bridge does not start,
`clauz3 ui` says so and leaves the terminal alone.

## `clauz3 start`

Start an approval service and an agent session in the current folder:

```bash
clauz3 start claude
```

Requires an installed, authenticated Claude Code CLI, version **2.1.283 or
newer**. The launcher checks the version before starting its services because
versions below that may not enforce the native-command restrictions. In an empty
project, the launcher offers a library chooser before starting the agent. Press Enter
to install the recommended File work bundle (`filesystem`), choose File
work + Git/GitHub, select individual bundled or global
libraries, or continue without tools. Selection is made by the user; the agent
cannot install libraries. Existing project libraries are preserved.

Without a terminal, install libraries first with `clauz3 install`; there is no
implicit installation or prompt on piped input. macOS and Linux are supported.
Claude uses its native terminal interface. Other providers use a line-oriented
Clauz3 terminal client over the same conversation host as the UI: type a prompt,
wait for the response, and use `/exit`, EOF, or Ctrl-C to stop. Piped prompts are
processed sequentially. The printed `clauz3 resume ID` command restores the
provider and conversation with fresh bridge credentials.

| Option | Description |
| --- | --- |
| `--no-browser` | Do not open the approver UI; sign in later with `clauz3 login-url`. The key is never printed. |
| `--approver-key-fd FD` | Hand the approver key to a trusted parent process; see [Approver key handoff](#approver-key-handoff). |
| `--embedded` | For a host that runs Claude itself: start the service, hand the key and the session's bridge to `--approver-key-fd`, start no agent, and stop when standard input closes. See [Embedded sessions](#embedded-sessions). |
| `--bridge-outside-agent` | `claude` in a terminal: clauz3 runs the MCP bridge itself and serves it on loopback HTTP behind a per-session bearer token, instead of letting Claude start it. See [Bridge outside the agent](#bridge-outside-the-agent). |
| `--host HOST` | Bind address for the approval service; defaults to `127.0.0.1`. |
| `--port PORT` | Bind on this port; default `0` chooses a free port. |
| `--allowed-host HOST` | Additional allowed `Host` header for container or reverse-proxy deployment (repeatable, or comma-separated in `$CLAUZ3_ALLOWED_HOSTS`). |
| `--policy PATH` | Use an operator-authored approval policy, with the installed roots authorized automatically. |
| `--model NAME` | Select the agent model (provider-specific name). |
| `--prompt TEXT` | Start the interactive session with this prompt. |
| `--skills-dir DIR` | Select inert skill documents from a folder; repeat for additional folders. |
| `--setup` | Reopen the library chooser for a project that already has tools. |
| `--unrestricted` | Enable native tools that can bypass Clauz3. Required for Codex, Antigravity, and OpenCode; optional debug mode for Claude and Pi. |
| `--workspace-edit` | Let the agent edit files inside the project with its own editor, except [protected paths](#workspace-edit); everything else still needs a proof. Claude and restricted Pi. |

The launcher creates fresh signing keys and separate submission and approver
tokens. The agent receives only the submission token and public verifying key;
the signing key stays in the service process and the approver URL goes to the
operator's terminal/browser. No environment exports or project configuration
edits are needed. The service must become ready before the agent starts; it
stops on agent exit, Ctrl-C, or SIGTERM. A service failure stops the agent.
Agent exit codes are preserved (`130` for interruption, `143` for SIGTERM).

Before launching an agent, it checks that the MCP bridge can initialize and
expose its selected session tools using the same Python installation. A broken
bridge stops startup with the underlying error. The MCP SDK dependency is
restricted to the supported 1.x series, including fresh `uvx` installations.

The default tool surface contains `mcp__clauz3__run`, which invokes
`clauz3 run` with Python source on stdin; `mcp__clauz3__tools`, which searches
the installed public API (use `view="source"` for implementation detail);
`mcp__clauz3__libraries`, the read-only
`clauz3 libraries` catalog (which may fetch the shared registry's YAML index); and `mcp__clauz3__status`, which reports active and
recent runs. `mcp__clauz3__list_skills` and `mcp__clauz3__read_skill` are always
available for built-in documentation and any operator-selected documents.
The agent can discover uninstalled libraries and
suggest install commands to the user. After installation, restart the session
to include newly selected roots. A session started without libraries can browse
the catalog, but refuses program execution. The agent cannot pass shell commands,
change runner flags or roots, or install tools through these interfaces.

Before submitting its first program, the agent is instructed to read the built-in
`builtin:clauz3-authoring` document. It explains imports, literal guarantee
arguments, supported control flow, loop limits, and proof/approval status. Tested
recipes appear in `list_skills()` when all required project library Python files
match the bundled versions. Edited or older copies do not get recipes advertised
as compatible. The recipes cover reading, writing one exact file without a
read, writing then reading back, grepping
named files, listing file names, and searching a directory of UTF-8 files using
symbolic string-list iteration. The directory recipe reports skipped paths;
binary or unreadable files can still abort it. A fixed-length loop is not a
complete traversal of an unknown-size directory. Generated library skill
files point to this guide rather than shipping an ellipsis-only program.

Session proofs have a **30-second CPU-time budget**, counted in the proof
worker's own CPU time and covering worker startup, source checking, and symbolic
construction. CPU time rather than wall time means a heavily loaded machine
slows a proof down instead of refusing it. A separate **wall-clock backstop**,
ten times the budget by default (300 seconds), bounds how long a starved or stuck
proof can hold the agent's call. The operator sets both per server, for example
`CLAUZ3_PROOF_TIMEOUT_SECONDS=60 CLAUZ3_PROOF_WALL_TIMEOUT_SECONDS=900 clauz3 ui`
(finite and positive; the backstop may not be shorter than the budget). The
agent cannot override either in a tool call. Individual solver checks also keep
their existing limits, clamped to the remaining CPU budget. Z3 measures those
per-check limits in wall time, so a session proof stretches each one by the
share of a core it has been getting (down to a fiftieth): on a busy host a check
gets about the CPU time it would get on an idle one; the worker's CPU watchdog
still enforces the budget if the host frees up mid-check. An unresolved obligation stops an interactive proof immediately
and is reported as unresolved, not disproved.
`scripts/proof_load_benchmark.py` (and `just load-test`) proves a trivial
program through the session worker with CPU burners on every core.

A deadline is never a disproof, and the agent is told so. The run is `refused`
with `deadline: "cpu"` or `deadline: "wall"` in its status and a message that
says which clock ran out, how much CPU the proof used, that nothing was shown
false and nothing ran, and what to change. A wall-clock deadline reports the
host's load average, since the usual cause is an overloaded machine. Deadlines
are refusals, never permission to execute. Standalone `clauz3 prove`/`run`
have no proof deadline.

A proof loads only the trusted libraries the program can reach: those it
imports (transitively, including helpers and package initializers), those
whose effects a loaded contract names by string, and any library that can
affect every program, which means one with a `policy.py` or one that registers a
solver model. A module outside every library that a library imports counts as
part of it. A program that imports nothing loads no library at all. The
approval request still names the session's complete library selection.
Effects are found by literal names only: a contract that names another
library's effect through a computed string refuses, as unsupported, when that
library is otherwise unused, so name it literally or import it. A broken
library the program cannot reach does not cause a refusal. `clauz3 prove` always
loads every root it is given.

Use `status()` when a harness backgrounds a call. It reports `checking`,
`proving`, `submitting_approval`, `awaiting_approval`, `executing`, and terminal
`completed`/`refused`/`failed`/`cancelled`/`approval_expired` states.
`awaiting_approval` is reported only after the service confirms the request is
pending. Approval waits use the separate approval timeout; they do not consume
the proof budget. When nobody decides before that wait runs out, the run ends
in `approval_expired`: nothing ran, no receipt was issued, and the agent is told
to resubmit when the approver is ready. Run status also carries `cpu_seconds`,
the proof worker's CPU time so far. Proof details
include the current obligation and, where available, its source line, call, and
predicate. `source_kind: submitted` positions refer to the original program,
including when required policies rewrite the proved copy. Injected obligations
are marked `required_policy` without invented source positions. Library or
unmapped generated expressions are identified separately without claiming
positions in the submitted program. MCP progress notifications expose the same information to supporting
clients. Status keeps at most 20 runs in memory for this bridge lifetime.
Only one run may be active; cancelling it terminates its owned worker group.

Native agent tools, user/project skills and custom commands, bundled skills,
hooks, and user/project settings are disabled for the session. Account skill
and plugin syncing is disabled for this invocation, and skill shell
preprocessing is disabled. `/doctor`, which otherwise survives bundled-skill
disablement, is explicitly disabled too. Only the session MCP configuration
is loaded. Restricted sessions also use Claude's `--restricted` mode to refuse
bypass-permissions mode and cloud-session creation. This uses Claude's
[CLI restriction flags](https://code.claude.com/docs/en/cli-reference), so a
current Claude Code installation is required. Authentication remains the
CLI's responsibility; custom authentication settings in ignored settings
files may need their environment-variable equivalents.

These are harness restrictions, not an OS sandbox. The harness, its managed
administrator configuration, the installed tool layer, and the local user
remain trusted. The standalone `config` command is a separate, more permissive
workflow; `start` neither requires nor rewrites its settings.

Native operator commands remain available, including `/status`, `/model`,
`/mcp`, `/help`, and `/context`. This is not a read-only command allowlist:
Claude's built-in configuration and session controls remain operator actions
outside clauz3's proof/approval workflow. Changing the model does not change
clauz3's proof or approval requirements. Use the model picker's session-only
option when you do not want to change your default.

`/status` describes the Claude session; use the clauz3 `status` tool for proof,
approval, and execution phases. Native `/skills` lists Claude skills, not the
selected inert documentation: use `list_skills` and `read_skill` for that.
Administrator-managed configuration remains trusted and may override the
session's settings.

If Claude prints tool-call markup as ordinary text, that is not an executed
tool call. Use `/mcp` to inspect the clauz3 bridge connection. Exit and relaunch
through `clauz3 start` to rerun its startup checks. When using
a local checkout, use its development environment so source updates take effect
on the next launch. Run this from the project the agent should work in:

```bash
uv run --project /path/to/clauz3 clauz3 start claude
```

For a persistent `clauz3` command backed by your checkout, run
`just install-editable` in that checkout. Source changes take effect on the
next launch; run `just reinstall` there when dependencies or command
definitions change. If the command is not on PATH, run `uv tool update-shell`
and open a new terminal. Keep your everyday checkout on `main` and use the
explicit `uv run --project` command above to test a separate feature checkout.

To test a fresh installed package from that checkout instead, bypass the `uvx`
cache:

```bash
uvx --no-cache --from /path/to/clauz3 clauz3 start claude
```

`--refresh-package clauz3` alone can still reuse an older tool environment for
the same local package version. An already running session also keeps its
original installation; exit it before relaunching. The startup check
lists `run`, `tools`, `libraries`, `status`, `list_skills`, and `read_skill`.
A banner missing any of these means that a different installation is running.

If a run is backgrounded, that does not mean it proved or reached approval.
Use `status`: only `awaiting_approval` confirms a pending request in the service.
A session whose tools do not include `status` is running a different installation
and may have no proof deadline. Restart it; resubmitting can start another
expensive proof without making an approval appear.

### Workspace edit

```bash
clauz3 start claude --workspace-edit
clauz3 start pi --workspace-edit
clauz3 ui --workspace-edit          # new conversations start in workspace edit
clauz3 start claude --embedded --workspace-edit --approver-key-fd FD
```

Supported: Claude Code and restricted Pi, in `clauz3 start`, the browser
workspace and (Claude) `--embedded`. Codex and Antigravity cannot be confined
yet (see the [design](../todos/workspace-edit.md)). `--workspace-edit` cannot
be combined with `--unrestricted`. The walkthrough is in
[Let the agent edit project files](../how-to/workspace-edit.md).

**In the browser workspace**, start the server with `clauz3 ui
--workspace-edit`. It snapshots the protected paths once, and every bridge it
issues in that project, for every conversation and chat bridge, restricted or
not, refuses runs after a protected change: a conversation in another tier
cannot run against trusted code an editing conversation changed. Each
conversation then chooses its tier before its first message with the
**Workspace edit** switch beside the agent picker (on for the first
conversation; New keeps the current conversation's tier where it is still
offered). Without the
server flag, in another workspace you switch to, or for an agent without the
tier, the switch is greyed out with a link to this section. A workspace-edit
conversation shows the badge *Workspace edit · Read/Edit/Write inside the
project; protected paths blocked*. When its agent starts, the workspace does
what `clauz3 start --workspace-edit` does: refuses a runtime inside the
project, checks the snapshot, and for Claude runs the same tool-surface probe
against the binary the `claude-agent-acp` adapter will run (pinned with
`CLAUDE_CODE_EXECUTABLE`). The snapshot is saved with the conversation;
resuming it refuses protected changes made since it started. Installing or
removing libraries from the browser takes a new baseline for conversations
started afterwards (conversations started before refuse their next run and
must be restarted); it is refused while any other protected path differs
from the current baseline, so a library change never adopts an edit nobody
reviewed. The server's default tier applies in the launch project only, and
`--tutorial` cannot be combined with `--workspace-edit`.
A conversation keeps its tier; start a new one to change it.

**Embedded hosts** receive the workspace-edit spec: `tools` is
`["Read", "Edit", "Write"]`, the settings carry the deny rules,
`workspace_edit` is `true`, and `verify` lists the exact `tools` and
`mcp_servers` the host must find in Claude's `system`/`init` event before
continuing; on any difference it must stop the session. The bridge it gets
refuses runs after protected changes either way.

A workspace-edit session is a tier between restricted and unrestricted. It
promises:

> The agent can create and edit files inside the project folder with its own
> editor. It cannot run commands, read or write outside the project, or use any
> tool besides that editor and the six Clauz3 tools. It cannot change Clauz3's
> configuration, the trusted layers, git metadata, or anything else Clauz3 or
> its trusted code reads as trusted. Everything else, and anything that leaves
> this machine, still needs a proof and, where the policy says so, a signed
> approval.

It does not promise that the project's files stay as they were (use version
control), that file contents are safe (the agent's edits are untrusted input),
or protection from the build: a file the agent edits can run code later, when
you, CI or a proved Clauz3 effect runs it.

**Protected paths.** The agent's editor is denied these paths, and Clauz3 does
not rely on that alone. Before the agent starts, the launcher snapshots them
outside the project. The bridge compares the workspace against that snapshot
three times per run: before the proof, before the approval request, and after
the receipt is verified but before any effect executes (so edits made while
the approver decides count too). It refuses the run if anything protected
was added, removed or changed:

| Path | Why |
| --- | --- |
| `.clauz3/`, `cz3tools/`, legacy `tools/` | installed libraries, policies, trusted layers |
| every top-level `*.py` (and other module files), every top-level folder's `__init__` file, every top-level symlink | the project root is an import root of trusted code; a planted `requests.py` would shadow the real package |
| `.git/config`, `.git/config.worktree`, `.git/hooks/`, `.git/info/`, a `.git` file, a `core.hooksPath` folder and every git configuration file (`[include]` target) inside the project, `.gitmodules` | git runs hooks and filters with your authority |
| `--policy` files and `--skills-dir` folders inside the project | they control approval and the agent's instructions |
| `.agents/`, `.agent/`, `.claude/`, `.codex/`, `.pi/`, `.gemini/`, `.cursor/`, `.vscode/`, `.devcontainer/`, `AGENTS.md`, `GEMINI.md`, `CLAUDE.md`, `CLAUDE.local.md`, `.mcp.json` | agent runtimes and editors load hooks, MCP servers, tasks and instructions from them |
| `Justfile`, `.justfile`, `Makefile`, `GNUmakefile`, `.github/`, `.gitlab-ci.yml`, `pyproject.toml`, `uv.lock`, `uv.toml`, `package.json`, `Dockerfile`, `Taskfile.yml`, `Rakefile`, `Cargo.toml`, `build.rs`, `.mise.toml`, `mise.toml`, `.tool-versions`, `Taskfile.yaml`, `Taskfile.dist.yml`, `Containerfile`, `compose.yaml`, `docker-compose.yml`, `.npmrc`, `setup.py`, `setup.cfg`, `tox.ini`, `noxfile.py`, `conftest.py`, `.pre-commit-config.yaml`, `.envrc` | run later by people or CI with more authority |

**The runtime must live outside the project.** The agent may edit anything
unprotected inside the project, so a workspace-edit session refuses to start
when Clauz3's Python environment (`sys.prefix`), its interpreter, the
`clauz3` package, any entry of its import path (`sys.path`, `PYTHONPATH`,
`PYTHONHOME`, `PYTHONUSERBASE`), its session store, the agent's executable or
Claude's configuration is inside the project, such as a project `.venv`,
`PYTHONPATH=src` or `node_modules/.bin/claude`. A `.pth` file or a patched
prover there would run before any check. Install Clauz3 outside the project,
for example with `uv tool install clauz3`.

Top-level names match case-insensitively: a `makefile` planted beside
`Makefile` counts. A symlink under a protected path is followed wherever it points,
and what it reaches is protected under the path through the link (for
example `cz3tools -> /shared/layers` protects
`cz3tools/email/trusted/effects.py`); a target inside the project is also
protected at its real location. A top-level symlink is followed when it
points at a package or a file. Git's object store,
refs and index are not protected: they are data, and ordinary git commands
rewrite them. Submodule git folders (`.git/modules/*/hooks`, `config`) are
not covered yet.

**Imports from the workspace.** Trusted code may import modules from the
project, and the agent can edit any that is not protected. The run worker
starts with an import guard: before any file inside the project is loaded,
the guard checks it against the snapshot and refuses it if it is not
protected (`refused to import myapp.db from myapp/db.py`) or if it changed
since the session started, so none of its code runs. It asks every import
finder, not only the path finder, and the modules loaded before it are
checked when it is installed. The worker and the bridge refuse to run when
their interpreter, environment or import path lies inside the project, and
the bridge refuses a trusted root inside the project that the snapshot does
not cover. If git cannot read the project's configuration, or a project
with a `.git` has no `git` program, the snapshot fails rather than leaving
out the hooks and include rows. This holds during execution too. As a second signal, the worker reports
the project files it has imported at the approval and execution checks, and
the bridge refuses any outside the snapshot. Move such code under
`cz3tools/` (or install it as a library) to use it in a workspace-edit
session. The worker runs with `-B` and a private `PYTHONPYCACHEPREFIX`, so proofs
neither write bytecode into the project nor read a `.pyc` planted in a
project `__pycache__/`; those caches are protected as well.

**Claude.** Claude runs with `--restricted --tools Read,Edit,Write
--permission-mode dontAsk`, no setting sources, the session settings that turn
off hooks, plugins and connectors, and an `Edit(...)` deny rule (matched in
any case) for every protected path, plus hidden top-level modules, bytecode
caches and agent instruction files (`AGENTS.md`, `CLAUDE.md`, ...) at any
depth, which the snapshot protects too. `--restricted` confines the file tools
(reads included) to the project. Workspace edit needs Claude Code 2.1.325 or
newer, the version its deny-rule matching is checked with in CI. Programs are
looked up on a `PATH` without entries inside the project (`.` and relative
entries included). The rules name the project by its absolute path, so a project
whose path contains a glob character (`*?[]{}()!\`) is refused at startup,
as is an extra protected path (`--policy` and any fact files a `.rules` policy loads, `--skills-dir`, `core.hooksPath`)
containing one. Before the session starts, the launcher runs the same command
once in print mode against an API address that refuses connections and reads
the tools Claude reports in its `init` event. Unless they are exactly `Read`,
`Edit`, `Write` and the six `mcp__clauz3__*` tools, with the Clauz3 bridge as
the only, connected, MCP server, startup fails and the agent does not start.
No model request is made. Clauz3's own processes run with
`PYTHONDONTWRITEBYTECODE=1`, so proofs leave no bytecode caches in protected
folders. Resume keeps the tier and checks the tools again. The first
snapshot is kept in the session store, and resume refuses if a protected
path changed since the session started; revert the change or start a new
session.

**Pi.** Pi's native `read`, `edit` and `write` do not confine paths, so a
workspace-edit Pi session uses a Clauz3-owned editor instead:
`read_file`, `write_file` and `edit_file` (exact, unique replacement). Each
path is resolved against the real project folder; a path outside it (by `..`,
an absolute path outside it or a symlink) or through a broken symlink is
refused, and
writes to a protected path are refused before anything is written. The
editor's rules cover everything the snapshot protects (including the real
locations behind symlinks under protected paths) and any path with a `.git`
component, a nested repository's included, agent instruction files at any
depth and top-level bytecode caches. A configured `core.hooksPath` folder is
refused even before it exists. So is what a protected symlink points to
inside the project (a linked trusted `effects.py`, a top-level `main.py ->
src/app.py`), and creating a folder at a protected file's name. Pi's agent folder (`PI_CODING_AGENT_DIR`,
default `~/.pi/agent`) must be outside the project. File system errors name only the
requested path. The pinned SDK's exact allowlist is the six bridge tools
plus these three, and the session's ready file must attest exactly those nine
before the conversation starts. Pi's own tools stay unavailable. A
conversation cannot switch between restricted and workspace-edit Pi; resume
keeps the tier. Node and the Pi runtime must live outside the project, like
Clauz3 itself. A `core.hooksPath` of `.` makes every write a protected one.

The check also refuses a run after any new or changed symlink anywhere in the
project, `.git` included, that resolves outside it, since an editor could write outside the
project through it. Paths with `..` are caught by where they land.

The snapshot is fixed for the session, so a change made by an approved Clauz3
effect, or by you in another terminal, also stops further runs. Review or
revert the change and start a new session.

### Selected skill documentation

```bash
clauz3 start claude --skills-dir ./.clauz3/skills --skills-dir ~/shared-skills
```

This adds selected documents to the owned `list_skills()` and `read_skill(id)`
interfaces. These interfaces always provide the built-in `clauz3-authoring` guide.
The list contains stable IDs, folder names and previews: frontmatter is returned
as inert text when present, otherwise the beginning of the document is shown.
The full document is read by ID, never by an agent-supplied file path.

Only `SKILL.md` files are selected, and their contents are snapshotted before
launch. Linked references and scripts are not made available implicitly.
Selected documents are not activated as native skills: frontmatter,
`allowed-tools`, hooks, shell substitutions and commands are documentation,
not permissions or executable configuration. These documents can guide the
model; all agent effects still go
through the installed trusted libraries and `clauz3 run`.

Selection refuses nested symlinks, unreadable/non-UTF-8 files, files over
256 KiB, more than 128 documents, more than 2 MiB of document content, or
folder trees with more than 4,096 entries. Previews are limited to 1,024
characters. Duplicate names have distinct IDs; repeated selection of the same
file is deduplicated. Malformed frontmatter is previewed as plain text.
Startup reports the selected document count and warns if no `SKILL.md` files
were found in the selected folders.

`clauz3 install --skills` generates `.clauz3/skills/<domain>/SKILL.md`; select
that folder explicitly with `--skills-dir ./.clauz3/skills`. Installing a
library, selecting its documentation, and enabling native skills are separate
operations. `start` does not enable native skills.

## `clauz3 resume`

```bash
clauz3 resume <session-id> --no-browser
```

On exit, `start` confirms that its approval service stopped and prints a
managed resume command. Resumption opens the recorded project and Claude
conversation with a new service, new credentials and the same restrictions.
Use this command instead of the bare `claude --resume` hint.

Non-secret session metadata lives under the user-wide clauz3 store's `sessions/`
folder (see `install --global` below). It records the conversation ID, project,
model, debug mode, policy and skill-directory selection, whether the bridge
runs outside the agent ([Bridge outside the agent](#bridge-outside-the-agent)),
plus content hashes.
Approval credentials, private login URLs and skill-document contents are not
stored there; the current login URL of each running server is kept only in the
`login/` folder described under [`clauz3 login-url`](#clauz3-login-url). Claude retains its conversation using its normal session storage.

On both start and resume, trusted roots must stay inside the project. The
selection fingerprint reads all Python files under `cz3tools/`, sources under
trusted roots, and their package initializers. Unreadable files, dangling Python
symlinks, or Python symlinks pointing outside the project abort startup, even
when they are outside an individual trusted root. Remove or fix these files
before starting a session; they are not silently omitted from the fingerprint.

Resume refuses changed library
Python sources or trusted-root targets, policy contents,
or selected skill documents. Start a new session to review a changed selection.
A per-conversation process lock prevents simultaneous managed resumes; separate
conversations each own their own approval service. Missing or invalid metadata
fails before starting a service. The original `--unrestricted` choice is retained
and displayed as debug mode when applicable.

`--no-browser`, `--approver-key-fd`, `--port` and `--prompt` are supported on resume. Service endpoints
and credentials are never recovered from conversation history. Ordinary `start`
sessions persist approval history and remembered decisions in
`approval-history.sqlite` under the user-wide clauz3 store. The **Profile and
history** link lets the operator inspect rules and include or exclude past
human decisions. See [remembered decisions](../how-to/approval-service.md#remember-decisions-across-sessions)
for matching rules and limitations. Explicit `--policy` sessions currently use
that policy alone and retain in-memory history.

## `clauz3 login-url`

```bash
clauz3 login-url [--port PORT] [--print]
```

Open the private approver sign-in link of a running `clauz3 ui`,
`clauz3 start`, `clauz3 resume` or `clauz3 approval-service` in your browser.
Use it when a browser tab says it is signed out, usually after the server
restarted, after `--no-browser`, or when the server was started by an agent or
in the background. Without `--port` it uses the most recently started server
that is still listening.

| Option | Default | Description |
| --- | --- | --- |
| `--port PORT` | most recent server | Use the server on this port. |
| `--print` | off | Show the link instead of opening it. Refused, with status `2`, unless standard output is a terminal. |

The browser is opened with the desktop opener only (`open` on macOS,
`xdg-open` under a graphical session elsewhere), with its output discarded so
an opener error cannot quote the link on the terminal. clauz3 never falls back
to a console browser, and it does not use `$BROWSER`. Without a desktop it
reports that no browser could be opened.

The link carries the approver key: anyone who reads it can approve any program.
Servers therefore never print it, and `login-url` writes it only to a browser,
or with `--print` only to a terminal. A pipe, a file, a log or an agent's shell
tool never receives it. Use `--print` only in a terminal that nobody else can
read: other agents can read terminals in multi-agent IDEs, and so can tmux
scrollback, CI logs and screen sharing. In a container, use
`docker exec -it <container> clauz3 login-url --print`.

Each server writes its link to `login/<port>.url` in the user-wide clauz3 store
(`$CLAUZ3_HOME`, default `~/.local/share/clauz3`) once it has bound its port,
replacing any link from an earlier start on the same port, and removes it when
it stops. A server that cannot bind a busy port leaves the running server's
link alone. The directory is mode `0700` and each file mode `0600`, so only
your user account can read them; nothing is written to the project. Saving is
best-effort: if the store cannot be written, the server prints one warning
(without the link). `clauz3 start` and `clauz3 ui` then keep running only if
they opened the browser, and otherwise stop with an error; set
`CLAUZ3_DOT_DECISION_TOKEN` to choose the key yourself. No file is written when
the key is handed to a host with `--approver-key-fd`. The command only reads
these files and asks the server's unauthenticated `/health` endpoint, without
the key, whether a clauz3 server still answers on that port. It exits with
status `2` and an error when no saved link belongs to a running server.

Browser sessions and the sign-in key are not kept across restarts, so a
restart always signs out open tabs.

### Embedded sessions

`clauz3 start claude --embedded --no-browser --approver-key-fd 3` is for a host
that drives Claude itself, for example through the Claude Agent SDK (Orca's
chat does this). clauz3 checks the bridge, starts the approval service with
fresh keys and tokens, and writes one JSON line to the descriptor. Besides
`origin`, `key` and `login_url`, it holds everything the host needs to start a
restricted Claude:

| Field | Use |
| --- | --- |
| `session_id` | The clauz3 session id. |
| `mcp_server_name`, `mcp_server` | The only MCP server to give Claude: `{command, args, env}`. Its `env` holds the submission token and verifying key, never the decision token or signing key, and a `no_proxy`/`NO_PROXY` that lets it reach the loopback service behind a proxy. |
| `allowed_tools` | The bridge's six tools, as Claude names them. |
| `tools`, `setting_sources` | Both empty: no built-in tools, no user or project settings. |
| `settings` | Claude settings that turn off hooks, connectors, plugins and executable skills. |
| `permission_mode` | `dontAsk`: anything not allowed is refused, never asked. |
| `cli_flags` | Claude CLI flags to pass as well: `--strict-mcp-config`, `--no-chrome`, `--restricted`. |
| `agent_env` | Environment to add for the Claude process: `ENABLE_CLAUDEAI_MCP_SERVERS=false` and the same `no_proxy`/`NO_PROXY`. |
| `env_unset` | `{prefixes, names}`: variables to remove from the Claude process's environment first (stale `CLAUZ3_APPROVAL*` credentials, another session's `CLAUZ3_RUN_STATUS_FILE`, `CLAUZ3_SESSION_LIFETIME_SOCKET`, and so on), as the terminal launch scrubs them. |
| `min_claude_version` | The oldest Claude Code the restriction set was verified with; the host should refuse an older one. |
| `instructions` | Text to append to Claude's system prompt. |

These are the restriction set the terminal launch applies, from the same
constants, so the two cannot drift.

clauz3 starts no agent and opens no browser (`--embedded` implies
`--no-browser`). Its standard input must be a pipe or socket the host holds:
clauz3 keeps the service running until it reaches end of file (the host
closes it, or exits), then stops the service. `--embedded` supports `claude`
only and refuses `--prompt`, `--model` (the host picks it), `--unrestricted`, a start without
`--approver-key-fd`, and a standard input that is closed, a terminal, a file
or `/dev/null`. It saves no session record, so `clauz3 resume` cannot reopen
it: the host owns the conversation, and each host launch is a new embedded
session.

### Approver key handoff

A program that embeds clauz3, such as an IDE with its own approval panel, can
receive the approver key directly. Open a pipe, let the child inherit its write
end, and pass that descriptor number, for example
`clauz3 ui --no-browser --approver-key-fd 3`. The
[approval service guide](../how-to/approval-service.md#hand-the-approver-key-to-a-host-application)
has a Python example.

`clauz3 ui`, `start`, `resume` and `approval-service` accept
`--approver-key-fd FD`. Once the service is ready, clauz3 writes one JSON line
to `FD` and closes it:

```json
{"origin": "http://127.0.0.1:49152", "key": "<approver-key>", "login_url": "http://127.0.0.1:49152/ui/login?key=<approver-key>"}
```

Read to end of file. If the process exits first, the read returns nothing.
Use `key` as `Authorization: Bearer <key>` on the decision endpoint, or load
`login_url` in a browser view to get an approver session cookie. With a
handoff, clauz3 saves no `login/<port>.url` file, so `clauz3 login-url` does
not know this server, and it prints only that the key was handed over. The
browser still opens unless `--no-browser` is given.

The descriptor must be open for writing and must not be standard input, output
or error, or a terminal; otherwise the command fails before starting anything.
The handoff never passes the key through arguments, environment variables or
standard output, which other processes, logs and terminal readers can see. The
descriptor is closed before the agent starts, so the agent never inherits it.

Who can read what:

| Channel | Readable by |
| --- | --- |
| Terminal output (stdout, stderr) | Anyone reading the terminal: other agents in a multi-agent IDE, tmux scrollback, CI logs, screen sharing. Never carries the key. |
| `login/<port>.url` (`0600` in a `0700` directory) | Processes running as your OS user. |
| `--approver-key-fd` pipe | Only the parent that created the pipe. |
| Browser | You. While the browser launches, the link is on the launcher command's (`open`, `xdg-open`) argument list, which `ps` shows to other local users. Use `--approver-key-fd` on shared hosts. |

Agents running inside a clauz3 session reach the host only through clauz3
tools. An agent with an ordinary shell running as your OS user can read your
files, including the saved link, so run such agents as a different OS user,
or use `--approver-key-fd`, when they must not be able to approve programs.

## `clauz3 libraries`

List or search available libraries without importing, cloning, or installing
their code:

```bash
clauz3 libraries
clauz3 libraries email
clauz3 libraries file --json
```

Results include bundled stdlib, the external libraries of the shared
[registry](../registry.md), and user-wide installations. Search matches names,
descriptions and metadata, with all search terms required. Each result shows
library dependencies, runtime requirements, visibility, source information, and
an install command. The JSON form is suitable for scripts.

External results come from the shared registry's `registry.yaml`, which
`clauz3 libraries` fetches over HTTPS when its cached copy (in the user-wide
store) is more than an hour old. A failed fetch is not retried for five
minutes; offline, the cached copy is used, and failing that the list shipped
with the package. `CLAUZ3_REGISTRY_URL` points at another copy (an `https://`
or `file://` URL, or a path) and `CLAUZ3_REGISTRY_URL=off` disables it, for
example on an air-gapped machine. It is not a live search of arbitrary
repositories, and nothing is cloned or executed.

A registry entry's `Registry:` line (JSON `accreditation`) states its
accreditation record, and its install command pins the accredited ref (JSON
`ref`). For an installed copy whose origin record names that commit, the line
begins `unverified:`: the origin record is a claim, not a check of the files.

"Project domains present" (JSON `installed: true`) means all of the entry's
domain directories exist locally; it does not attest their origin or version.

A `Warning:` line (JSON `warnings`) flags a user-wide library still in the old
`tools/` layout. A `Problem:` line (JSON `problems`) names an installed library
that cannot be loaded, the file and the cause; while it is selected, every
program is refused. See
[Libraries that cannot be loaded](../how-to/install-layers.md#libraries-that-cannot-be-loaded).
A `Needs setup` line (JSON `setup`) names an installed library with a required
setting that is missing or a setting that is invalid; its effects fail until
it is set (see [`clauz3 settings`](#clauz3-settings)). The agent's `libraries`
and `tools` calls report the same, so it does not write a program that will
fail at run time.
Discovery is an allowed agent operation; installation remains an operator action.

## `clauz3 prove`

Prove guarantees for a target function in one or more entry files. Each entry
is parsed and proved on its own, against the same trusted roots and the same
explicit import roots; without `--import-root`, each entry's default roots come
from its own directory, exactly as when it is proved alone. Files are never
concatenated, so a `main` in one cannot shadow another's.
Proving several entries in one invocation pays interpreter and import start-up
once instead of per file.

Python callers should use `clauz3.prover.prove_path(entry, trusted_roots=...)`.

```
clauz3 prove [--trusted-root PATH ...] [--trusted-roots PATH ...]
             [--import-root PATH ...] [--import-roots PATH ...]
             [--allow-import MODULE ...]
             [--target NAME]
             ENTRY [ENTRY ...]
```

| Option | Description |
| --- | --- |
| `ENTRY` | Path to an entry file containing the target function. Repeatable; each entry is proved separately. |
| `--trusted-root` | Trusted package root with effects and contracts. Repeatable. |
| `--trusted-roots` | One or more trusted roots (space-separated). |
| `--import-root` | Root used to locate imports and trusted modules, in supplied order. Explicit roots replace the default roots. It does not authorize nontrusted library source. Repeatable. |
| `--import-roots` | One or more ordered import roots (space-separated), with the same selection rules. |
| `--allow-import` | Module name or dotted prefix permitted beyond the default allowlist. Origin and supported-surface checks still apply. Repeatable. |
| `--target` | Function name to prove (defaults to `main`). |

Without explicit import roots, file-based `prove`, `run`, and `policy-check`
use the current directory followed by the entry file's parent directory.
With either import-root flag, they use the supplied roots in order without
adding those defaults. Include `--import-root .` explicitly when the trusted
package is below the current directory. These roots select project imports;
normal environment paths remain available, subject to origin checks.

Large trusted dependency graphs can require higher process-level
`CLAUZ3_MAX_DEPENDENCY_MODULES` (default `256`) or
`CLAUZ3_MAX_DEPENDENCY_AST_NODES` (default `500000`) values. These positive-integer
settings also apply to `run`, `policy-check`, and `approval-service`; see
[trusted dependency work limits](python-subset.md#trusted-dependency-work-limits).

With one entry, each result line reads `NAME: CONCLUSION ...`; with several,
each line is prefixed with its entry path. The exit status is the worst across
entries: `0` when every entry proves, `1` when any obligation fails or no target
is found, and `2` for a configuration error or an entry that cannot be read or
parsed. An error in one entry does not stop the others from being proved.

Exits non-zero if any proof obligation fails. See the [Python subset
reference](python-subset.md) for what the prover understands and the
[import allowlist](python-subset.md#import-allowlist) for what untrusted
source can import without `--allow-import`.

## `clauz3 run`

Prove a program, submit it to an approval service, and only execute `main`
after receiving an approval receipt. The approval service URL is read from
`CLAUZ3_APPROVAL_SERVICE`, `CLAUZ3_APPROVAL_URL`, or
`.clauz3/approval-service.json`.

```
clauz3 run [--trusted-root PATH ...] [--trusted-roots PATH ...]
           [--import-root PATH ...] [--import-roots PATH ...]
           [--allow-import MODULE ...]
           [--target NAME] [--approval-timeout SECONDS]
           [--step-budget N]
           [PROGRAM]
```

| Option | Description |
| --- | --- |
| `PROGRAM` | Program path, or stdin when omitted or `-`. |
| `--trusted-root` / `--trusted-roots` | Same as `prove`. |
| `--import-root` / `--import-roots` | Same as `prove`. |
| `--allow-import` | Same as `prove`; checked during preflight and execution. |
| `--target` | Function to prove and run (default `main`). |
| `--approval-timeout` | How long to wait for the approval decision. When it runs out, `run` prints `approval expired: ...` and exits with status `4`; nothing ran. |
| `--step-budget` | Maximum interpreter nodes evaluated (default `1000000`). Exhausting the budget aborts execution; effects already performed are not rolled back. |

The approved receipt is exposed to the executing process as
`CLAUZ3_APPROVAL_RECEIPT`.
For stdin input, the default import root is the current directory; explicit
roots retain the same ordered selection as file input.

## `clauz3 tools`

List trusted tools and contracts visible from this repository.

```
clauz3 tools [--trusted-root PATH ...] [--trusted-roots PATH ...]
             [--import-root PATH ...] [--import-roots PATH ...]
```

Useful for confirming that a trusted layer is discoverable and that its
`@contract` helpers register as expected.

Without `--trusted-root`, `tools` (like `run`, `policy-check` and `start`)
discovers every `cz3tools/<domain>/trusted` and `cz3tools/<org>/<domain>/trusted`
below each import root, by the same rule `install` uses; see
[Publishing trusted layers](../how-to/publish-layers.md#repository-layout).
Each item is shown by its path below `cz3tools/`, which is its import path:
`effect acme/lims/trusted/effects.py:pipette(plate)` is importable from
`cz3tools.acme.lims.trusted.effects`.

## `clauz3 approval-service`

Start a localhost FastAPI approval service with REST endpoints and a browser
UI.

```
clauz3 approval-service [--host HOST] [--port PORT] [--policy POLICY]
                        [--trusted-root PATH ...] [--trusted-roots PATH ...]
                        [--import-root PATH ...] [--import-roots PATH ...]
                        [--no-auth] [--approver-key-fd FD]
```

| Option | Default | Description |
| --- | --- | --- |
| `--host` | `127.0.0.1` | Bind host. |
| `--port` | `8765` | Bind port. |
| `--policy` | _(none)_ | JSON approval policy for auto-decisions (see below). |
| `--trusted-root` / `--trusted-roots` | _(none)_ | Operator-authorized trusted roots, in supplied order. No automatic discovery. |
| `--import-root` / `--import-roots` | current directory | Operator-authorized import roots, in supplied order. |
| `--no-auth` | off | Disable the submission and approver credentials for localhost demos. |
| `--approver-key-fd FD` | _(none)_ | Hand the approver key to a trusted parent instead of saving it; see [Approver key handoff](#approver-key-handoff). |

With `--policy`, supply at least one explicit trusted-root or import-root flag.
The two ordered root lists configure one authorized layer. A request must select
that exact pair after path canonicalization; a different root, an added root, or
a different order receives HTTP 403 before any trusted Python is imported.
Use the same explicit root flags on the runner to avoid its default entry-parent
import root changing the selection. The operator must control the code reachable
through these roots; the path configuration does not sandbox Python imports.

Authorized requests are evaluated against policy-admin rules before a human is
asked: a match resolves the request as `auto_approved` or `auto_rejected`,
otherwise it stays pending. Without `--policy`, the service leaves decisions to
the user and does not load the request's trusted modules. See
[Approval policies](../todos/approval-policies.md).

See [Run the approval service](../how-to/approval-service.md) for the operational
flow.

## `clauz3 policy-check`

Dry-run an approval policy against a program and report the auto-decision
(`auto_approved`, `auto_rejected`, or `ask`) without starting a service or
executing the submitted program. This is the policy admin's authoring tool: it
runs the same entailment checks the service would, importing trusted modules.
The operator's selected roots authorize this local evaluation.

```
clauz3 policy-check [PROGRAM] --policy POLICY [--target NAME] [--asker KIND] [--expect DECISION]
```

| Option | Default | Description |
| --- | --- | --- |
| `PROGRAM` | stdin | Program path, or stdin when omitted or `-`. |
| `--policy` | _(required)_ | Approval policy to evaluate: JSON, or a `.rules` file in the [rule language](../design/rule-language.md). |
| `--trusted-root` / `--import-root` | discovered | Roots used to prove the clauses. |
| `--target` | `main` | Function to evaluate. |
| `--asker` | _(none)_ | Host-attested asker kind (`owner`, `member`, `automation`, `bot`) for rules that select on `asker`; without it, asker-scoped approval rules never apply and asker-scoped denials always do. |
| `--expect` | _(none)_ | Exit non-zero unless the decision matches this value. |

See [Approval policies](../todos/approval-policies.md).

## `clauz3 policy-compile`

Check a `.rules` approval policy and print the ground JSON policy it compiles
to. Rules are grounded against the facts in the file and the fact files it
loads (`facts rel(str) from "file.csv" with header.`); nothing is proved and no
trusted module is imported. The output's `fact_files` list names each fact file
read, its row count and the SHA-256 of its contents. Warns on stderr about a
fact file with no rows and a decision rule with no solutions. Exits `2` if the
rules file or a fact file is missing, a fact file is malformed, or the rules
break a rule of the language.

```
clauz3 policy-compile RULES
```

See the [rule language design](../design/rule-language.md).

## `clauz3 mock-approval-service`

A scripted decision server for tests and demos. The config JSON drives the
returned decision (e.g. `{"decision": "approved_once"}`); `decision` must be one
of the exact strings listed under
[User decisions](../how-to/approval-service.md#user-decisions), and the mock
exits 2 on any other value.

```
clauz3 mock-approval-service --config CONFIG [--host HOST] [--port PORT]
```

| Option | Default | Description |
| --- | --- | --- |
| `--config` | _(required)_ | JSON decision config. |
| `--host` | `127.0.0.1` | Bind host. |
| `--port` | `8765` | Bind port. |

## `clauz3 install`

Copy a trusted `cz3tools/` layer into a project's `.clauz3/cz3tools/` (or the
user-wide store with `--global`).

```
clauz3 install [--into PATH | -g/--global] [--skills] [--force] SOURCE
```

| Option | Description |
| --- | --- |
| `SOURCE` | `stdlib:<name>`, `global:<domain>`, git source, local project containing `cz3tools/`, or a `cz3tools/` folder directly. |
| `--into` | Destination project root (defaults to the current directory). |
| `-g`, `--global` | Store the library for later selection into projects. Mutually exclusive with `--into`. |
| `--skills` | Also generate `.clauz3/skills/<domain>/SKILL.md` (or `skills/<domain>/` in the user-wide store) for each installed domain. |
| `--force` | Overwrite an existing trusted layer at the destination. |

The CLI also installs the dependencies a library declares. It preserves dependencies already present in the destination,
even with `--force`; that flag applies to the requested library. Runtime packages
and executables (for example DuckDB or `gh`) must be provisioned separately.

Descriptions and setup come from `cz3tools/<domain>/clauz3.yaml`. An optional
source-root `clauz3.yaml` (`kind: package`) supplies shared requirements, copied
into an installed `.clauz3-package.yaml` snapshot beside each domain manifest.
Tests and root-level documentation stay in the source tree.

Sources without either manifest install successfully (exit 0) with a warning
on stderr for each missing domain manifest. `--skills` still generates their
effect/contract API guides. Omitting only the optional package manifest produces
no metadata warning. A declared package with a missing domain manifest, invalid
metadata, or conflicting requirements fails (exit 2) before copying domains.
See [Library manifests and setup](library-manifests.md).

Global installation is a reusable user-wide store:

```bash
clauz3 install -g stdlib:filesystem
clauz3 libraries global:
clauz3 install global:filesystem
```

The last command copies the selected library and its declared dependencies into
the current project's `.clauz3/cz3tools/` directory. It does not create symlinks or add
global directories to import/trusted roots. Subsequent global updates do not
change existing project copies. Global libraries also appear in the startup
chooser under individual selection. Private repositories still require access
through the user's git credentials.

The default store is `$XDG_DATA_HOME/clauz3` (or `~/.local/share/clauz3` when
unset). Set `CLAUZ3_HOME` to override the store root. Each copied domain can be
selected as `global:<domain>`; other domains in the store are not copied.

Installed libraries are imported as `cz3tools.<domain>.trusted` from the
project's `.clauz3/` directory. When no `--import-root` is given, commands use
the working directory with its `.clauz3/` ahead of it, whether or not
`.clauz3/` exists yet, so installing a first library does not change an active
session's authorized layer. Explicit `--import-root` values are used exactly as
given. Layers the project authors itself
may stay in a top-level `cz3tools/`.

See [Install trusted layers](../how-to/install-layers.md) for the recommended
workflow.

## `clauz3 lint`

Check a trusted layer's declarations against what its bodies actually do.

```
clauz3 lint PATH [PATH ...]
```

| Option | Description |
| --- | --- |
| `PATH` | A Python file, or a directory whose `*.py` files are all checked. |

This command runs [Deal](https://deal.readthedocs.io/)'s linter with support
for ClauZ3's native condition decorators. It can report:

- `DEL011 pre contract error` when a checked caller passes an argument that
  the callee's `@clauz3.requires(...)` forbids.
- `DEL012 post contract error` when a body returns `-1` under
  `@clauz3.ensures(lambda result: result > 0)`.
- `DEL050 missed marker (syscall)` when a body calls `subprocess.run` but
  its optional `@deal.has(...)` declaration lacks `syscall`.
- `CLZ001 text passed to a shell` for `shell=True` (or any `shell=` that is not
  a literal false value), `os.system`, `os.popen`, `subprocess.getoutput`,
  `asyncio.create_subprocess_shell` and argument lists such as
  `["sh", "-c", ...]`. Options unpacked into a `subprocess` call are reported
  too, because they may turn the shell on. It does not see `shell` passed by
  position, `os.exec*` and `os.spawn*`, a command built elsewhere, or a Windows command written as one string
  (`"cmd /c ..."`) or with a shortened PowerShell option (`-e`), and there is no way to silence it for one line. This one is clauz3's own check; the
  [threat model](../explanation/threat-model.md#the-event-is-right-and-the-body-does-more)
  shows why it matters.

Contract checks do not require `@deal.has`. Adding it opts into marker
checks; `@clauz3.trusted` alone declares the proof boundary and supplies no
markers. Lint inspects trusted bodies, which the prover skips.

The command checks the original file and, when needed, a temporary copy with
native conditions and aliased Deal decorators rewritten to Deal's spelling
and `predicate=` renamed to `validator=`. The copy is a file so Deal can use
its call-inference engine. Results from both passes are deduplicated and
report the original source lines. Only the file being checked is rewritten:
native or aliased
preconditions on imported callees can still be missed
([known limitation](https://github.com/cmungall/agent-deal/issues/173)).

Exit status is `0` when no violations are found, `1` for violations, and `2`
for a path or parse error. Bundled stdlib tools run lint from their
`tests/Justfile`, and worked examples run it from their example `Justfile`.

## `clauz3 test`

Run a library's bundled test suite by invoking its `tests/Justfile` with
[`just`](https://just.systems). The source is resolved the same way as
`install`.

```
clauz3 test [--recipe RECIPE] SOURCE
```

| Option | Description |
| --- | --- |
| `SOURCE` | A bundled stdlib tool (such as `stdlib:filesystem`), a local project path containing a `tests/` folder, or a `tests/` folder directly. |
| `--recipe` | The `just` recipe to run (default: `test`). |

The command exits with the recipe's exit status, so it composes with CI. The
bundled libraries' tests use `clauz3 prove`/`policy-check`, which are purely
static: the prover records each trusted-effect call as a fact and never runs
the function body, so no real side effects fire. A library whose tests instead
drive `clauz3 run` would execute real effects and should mock them first.

## `clauz3 credentials`

Manage API tokens and other secrets that trusted libraries read at runtime.
They are kept in `credentials.json` under `$CLAUZ3_HOME` (default
`~/.local/share/clauz3`), which is written with mode `0600`. Values never
enter the agent's environment, and no command prints them.

```
clauz3 credentials set NAME [VALUE]
clauz3 credentials list [--json]
clauz3 credentials unset NAME
clauz3 credentials connect SERVICE --scope SCOPE [--trusted-root DIR]
clauz3 credentials revoke SERVICE
```

| Subcommand | Description |
| --- | --- |
| `set` | Save `NAME` (uppercase, such as `SLACK_BOT_TOKEN`). Without `VALUE` it prompts without echo, or reads standard input when piped, so the secret stays out of shell history. Surrounding whitespace is trimmed, and the value must be a single line of at most 16 kB. |
| `list` | Show every stored credential and every credential declared by the libraries visible from the current directory, with its source: `environment`, `store`, `none`, or `error` when the store cannot be read. |
| `unset` | Remove `NAME` from the store. Variables set in the environment are left alone. |
| `connect` | Grant `SERVICE` the named scope: opens the provider's consent page, or Clauz3's token page, and waits for you. The service must be declared by a library installed with `clauz3 install` (in the project or user-wide), or by a library named with `--trusted-root`; a library in the project's own `cz3tools` is not used. |
| `revoke` | Revoke a service connection made with the `connect` effect or the Libraries page: the tokens are revoked at the provider when the library declares a revocation endpoint, then removed from the keychain or token file. |

`list` also shows each service connection (`notes: connected (read;
keychain)`), and `--json` adds them under a `connections` key; token values
are never printed. Connections are described in
[Connect a service](../how-to/connect-service.md).

A library reads a credential with `clauz3.credentials.get_credential(NAME)`,
which checks the environment first and then the store. Agent programs cannot
import `clauz3.credentials`. Libraries declare the values they need as
`settings` in their manifest (see
[Library settings](library-manifests.md#library-settings)); a secret setting
is a credential stored here, and `credentials list` includes it. Prefer
[`clauz3 settings`](#clauz3-settings), which validates values against the
declaration.

## `clauz3 settings`

List, set or clear the settings a library declares in its manifest, such as
web_search's `CLAUZ3_SEARCH_URL` (see
[Library settings](library-manifests.md#library-settings)). They are the same
settings the Libraries page of `clauz3 ui` shows.

```
clauz3 settings list [LIBRARY] [--json]
clauz3 settings set LIBRARY NAME
clauz3 settings unset LIBRARY NAME
```

| Subcommand | Description |
| --- | --- |
| `list` | Each setting of `LIBRARY` (by default, of every installed library): whether it is secret and required, and its state: `set` (with its source, `environment`, `store` or `default`), `missing` (required and not set), `unset` (optional), `invalid`, or `error` (the store cannot be read). Defaults and values saved with `clauz3 settings set` (or the Libraries page) for non-secret settings are shown. Secret values, environment values and values saved with `clauz3 credentials set` never are. |
| `set` | Read a value from a prompt (hidden for secrets) or from standard input when piped, validate it against the declaration (a URL, or one of the declared choices), and save it. Values are never taken from the command line. |
| `unset` | Remove the stored value. An environment variable or the manifest default still applies. |

`LIBRARY` is the name of a library installed in the current project, such as
`web_search` or `google_workspace/gmail`. Values are kept in the host's store
(`credentials.json` under `$CLAUZ3_HOME`, mode `0600`), the same store as
[`clauz3 credentials`](#clauz3-credentials), never in a project. A setting
resolves from the environment variable of the same name first, then the
store, then the manifest default.

```bash
clauz3 settings set web_search CLAUZ3_SEARCH_URL   # prompts for the URL
op read op://dev/brave/key | clauz3 settings set web_search CLAUZ3_SEARCH_API_KEY
```

## `clauz3 config`

Configure a repository for clauz3-mediated agent access by writing the default
Claude Code permissions to `.claude/settings.json`: read-only inspection
(`Read`, `Glob`, `Grep`) plus the `clauz3` CLI (`Bash(clauz3:*)`). With these
settings an agent reaches every side-effecting tool through `clauz3`, where the
prover checks its contract first.

```
clauz3 config [--into PATH] [--force]
```

| Option | Description |
| --- | --- |
| `--into` | Project root to configure (defaults to the current directory). |
| `--force` | Overwrite an existing `.claude/settings.json` with the defaults. |

`config` is idempotent: if `.claude/settings.json` already exists, its entries
(including any extra allows and a custom `defaultMode`) are preserved and only
the missing default permissions are merged in. It is the configuration
counterpart to `install`; together they move toward a single command that
ensures a repo is set up and its tools installed.

## Bridge outside the agent

By default Claude starts clauz3's MCP bridge as a stdio server, so the bridge,
and the worker that runs each approved program, are the agent's children. They
inherit the agent's environment, and any OS sandbox a host wraps around it.

`clauz3 start claude --bridge-outside-agent` runs the bridge as clauz3's own
child, with clauz3's environment, and serves its six tools on
`http://127.0.0.1:<port>/mcp`. Claude's `--mcp-config` is a file in the session's
private temporary directory (mode 0600) with an `http` entry and an
`Authorization: Bearer <token>` header; the token is new for every session, and
any request without it is refused (401). The agent's environment
no longer carries the runner's `CLAUZ3_APPROVAL_*` credentials.

A host can then strip credentials from the agent's environment, or run it in a
sandbox, without starving the trusted layers: Orca's restricted terminal
workers start Claude through a shim that does both, and approved programs still
reach Orca, GitHub and Slack with the credentials clauz3 was started with.

The bearer token lets its holder run programs in clauz3's trusted environment,
so it is never on a command line, where other local users could read it
(`/proc/<pid>/cmdline`, `ps`); only the session's own user can read the config
file. clauz3 starts the agent only once the bridge answers (401 without the
token), and reports the bridge's last line if it exits first. A
`--workspace-edit` session's tool check runs against the same HTTP bridge,
without the runner's credentials.

clauz3 binds the loopback listener itself and hands the bridge the descriptor,
so the port is never free for another process to take, and it stops the agent
if the bridge exits. The bridge drops the token from its own environment on
startup, so the workers and approved programs it starts never see it. The
session record remembers the flag: `clauz3 resume` serves the bridge outside the
agent again (`resume --bridge-outside-agent` also asks for it explicitly).

