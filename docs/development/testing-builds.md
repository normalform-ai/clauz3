# Testing builds day to day

Two recipes cover everyday testing: one keeps a stable `clauz3` running from
`main`, and one tries a branch, pull request or worktree beside it without
touching the global install. Run them from any clauz3 checkout.

## `just stable [bridges]`

```bash
just stable            # no chat bridges
just stable terminal   # CLAUZ3_BRIDGES=terminal
just stable slack,terminal
```

1. Checks that `~/repos/clauz3` is on `main` with no uncommitted changes, and
   refuses otherwise. It never switches branches or discards work for you.
2. Checks that nothing is listening on the port. If something is, it names the
   process and how to stop it (Ctrl-C in its terminal, or `kill <pid>`), and
   exits without pulling or installing. It never stops the other server.
3. Runs `git pull --ff-only`.
4. Reinstalls the global editable tool:
   `uv tool install --no-sources --editable ~/repos/clauz3 --with-editable ~/repos/clauz3-tools-slack --reinstall`.
   The Slack repository is included only if it exists.
5. Starts `clauz3 ui --port 8765` in `~/repos/stuff`, with `CLAUZ3_BRIDGES`
   set to the optional argument (empty: no bridges).

| Variable | Default |
| --- | --- |
| `CLAUZ3_STABLE_REPO` | `~/repos/clauz3` |
| `CLAUZ3_STABLE_DIR` | `~/repos/stuff` |
| `CLAUZ3_STABLE_PORT` | `8765` |
| `CLAUZ3_STABLE_SLACK_REPO` | `~/repos/clauz3-tools-slack` |

The server runs in the foreground; stop it with Ctrl-C.

## `just try <ref-or-path> [dir]`

```bash
just try ../my-worktree           # a local checkout or worktree
just try cmungall/some-branch     # a branch, tag or commit on GitHub
just try 64                       # a pull request, by number
just try 64 ~/scratch/pr64        # in a project folder you choose
```

- A path that exists runs that checkout's own environment with
  `uv run --project <path> clauz3 ui`. Relative paths (the target and `dir`)
  are resolved from where you run `just`.
- A pull-request number is resolved to its head commit with `gh pr view`.
- Any other value is a git ref, run with
  `uvx --from git+https://github.com/normalform-ai/clauz3@<ref> clauz3 ui`.
  uv caches the build per commit, so a second try of the same commit is fast.

`just try <PR number>` runs that pull request's code as you, with access to
everything your account can reach. Read the diff first, especially for a PR
from a fork.

It serves on the first free port from 8766 (`CLAUZ3_TRY_PORT` changes the
start), so it runs alongside `just stable`. The project folder is a new
temporary directory unless you pass one. It prints the port, the folder, and
how to stop it: Ctrl-C, or `kill` with the printed process ID. The global
`clauz3` tool is never reinstalled.

## Signing in

Both recipes open the workspace in your browser already signed in, on every
start and restart, and you never see or paste the approver key. The key still
guards `127.0.0.1`: other programs running as you, such as agents with a
shell, can reach that port, and the key is what stops them approving their
own programs.

The key is kept out of every place another program could read it:

- **Terminal and logs:** clauz3 never prints it.
- **Command line:** the browser is not opened with the sign-in link, which
  would put the key in the opener's arguments (visible to `ps`). clauz3 writes
  a small sign-in page beside the saved link (a 0600 file in a 0700 folder
  under the clauz3 data folder) and opens that file. The page sends the
  browser to `/ui/login#approver=…`; browsers never send a fragment to the
  server, and the sign-in page there removes it from the address bar and
  trades it for an HttpOnly session cookie with one POST.
- **Environment:** the key is never set in an environment variable.

The page is removed when the server stops. Processes running as you can read
your files, so like the saved link it is no defence against them; it keeps
the key out of shared places such as terminals, process lists and logs.

If a tab is signed out (after a restart, say), run `clauz3 login-url` to open
a signed-in tab again, the same way.

Each server keeps its own approver sign-in link; `clauz3 login-url --port <port>`
finds the right one.
