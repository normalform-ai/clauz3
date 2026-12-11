# Let the agent edit project files

A restricted session gives the agent only the six Clauz3 tools: every file it
reads or writes goes through a proved `run`. That is the right default, but it
makes ordinary code and document editing slow. A **workspace-edit** session
lets the agent use its own editor inside the project folder, and keeps
everything else behind Clauz3 proofs and approvals.

```bash
clauz3 start claude --workspace-edit
clauz3 start pi --workspace-edit
```

In the browser workspace, start it with `clauz3 ui --workspace-edit` and turn
on **Workspace edit** beside the agent picker before the first message; the conversation then shows a
*Workspace edit* badge. The switch is greyed out, with a link explaining why,
for agents that cannot be confined.

Supported agents: Claude Code and Pi, in `clauz3 start` and `clauz3 ui`. Codex and
Antigravity are not supported yet, because their tool surface cannot be
confined; see the [design notes](../todos/workspace-edit.md).

## What the agent can and cannot do

The agent can read, create and edit files inside the project with its editor:
Claude's own `Read`, `Edit` and `Write`, or for Pi, Clauz3's `read_file`,
`write_file` and `edit_file`, which check every path themselves. There is no
delete tool. Reading includes any unprotected secret in the project, such as
`.env`, `*.pem` or `.npmrc`, which a restricted session keeps behind a proved
`run`: keep secrets out of the project, or use a restricted session. It
cannot:

- run commands (there is no shell tool), fetch web pages or use other tools;
- read or write outside the project, including through symlinks or `..`;
- change the [protected paths](../reference/cli.md#workspace-edit): Clauz3's
  `.clauz3/` folder and trusted layers, git's config and hooks, agent
  configuration such as `.claude/` and `CLAUDE.md`, build and CI files such as
  `Justfile` and `.github/`, and top-level Python modules that could shadow a
  package trusted code imports.

Everything that leaves the machine, or touches files through an installed
library, still goes through `run`, with the same proof and approval as a
restricted session.

The agent's edits are untrusted. Clauz3 never reads them as configuration, but
the build might run them later: review the diff before you run tests or build
scripts the agent changed.

## Before you start

Install Clauz3 and the agent CLI **outside** the project, for example with
`uv tool install clauz3` and a global `npm install -g` of the agent. A
workspace-edit session refuses to start when either lives inside the project
(a project `.venv` or `node_modules`), because the agent could edit them.

## What happens at startup

For Pi, the launcher snapshots the protected paths the same way, and the Pi
session must attest exactly the six Clauz3 tools and the three editor tools
before the conversation starts. The rest of this section describes Claude.

```text
$ clauz3 start claude --workspace-edit
MCP bridge checked: run, tools, libraries, status, list_skills, read_skill. ...
Approval service: http://127.0.0.1:52011
Approver UI opened in your browser.
Workspace-edit session: the agent may edit project files natively; protected paths are denied and checked before every proof.
Clauz3 session: 3c0f...
```

Before Claude starts, the launcher:

1. **Snapshots the protected paths** into its private session folder, outside
   the project.
2. **Checks the tool surface.** It runs the same Claude command once in print
   mode, pointed at an API address that refuses connections, and reads the
   list of tools Claude reports. Unless that list is exactly `Read`, `Edit`,
   `Write` and the six `mcp__clauz3__*` tools, and the only MCP server is the
   connected Clauz3 bridge, the session does not start. No model request is
   made, and nothing is saved.

Claude then runs with `--restricted --tools Read,Edit,Write`, no setting
sources, no hooks or plugins, and an `Edit(...)` deny rule for every protected
path.

## Example: draft natively, send through a proof

With the email example installed (`clauz3 install examples/email`), ask:

> Draft a short note to bob@example.com about Friday's court booking in
> `notes/booking.md`, then send it.

The agent writes `notes/booking.md` with its own `Write` tool: no proof, no
approval. To send, it submits a program to `run` that calls the installed
`send_email` effect with the note's text and a guarantee that only Bob
receives it. Clauz3 proves the program and asks you to approve it in the
browser, exactly as in a restricted session.

## When a protected path changes

The deny rules should stop the agent's editor from touching a protected path.
Clauz3 does not rely on them alone: before every proof, and again just before
every approval request, the bridge compares the workspace with the startup
snapshot. If anything protected changed, the run is refused:

```text
phase: refused
exit code: 2
Refused: protected paths changed since this session started:
  changed: Justfile
Native edits may not touch Clauz3's configuration, the trusted layers, ...
```

This also happens when the change came from you, from another tool, or from an
approved Clauz3 effect: the snapshot is fixed for the session. Review or revert
the change, then start a new session.

## Resume

`clauz3 resume <session-id>` keeps the tier and checks the tool surface
again. It refuses if a protected path changed since the session started.
