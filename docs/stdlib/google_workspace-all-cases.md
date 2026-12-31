# Google Workspace — all cases

Each case is a small program with the guarantees it states. Each is labelled with
the outcome to expect and the reason for it:

- **Expected: proves**. Every possible run keeps the guarantees.
- **Expected: rejected**. Some run would break a guarantee or a tool's
  precondition. These programs are wrong on purpose, so a rejection is the correct
  result. Jump to [cases that are rejected](#cases-that-are-rejected).

Some cases also show what the checker prints. `proved!` is followed by what was proved:
a `guarantee` for each one stated, and an `assertion` for each precondition of a call.
`failed guarantee` means that a guarantee can be broken, and `failed assertion` that a
tool's precondition can be.
After `Example:` is a counterexample: values the tools could return for which the
program does the wrong thing.

`partially proved` means that the checker could not check a guarantee, which also counts
as a rejection. That happens to one case, `dry_run_only_default_fail`, because the
program leaves out an argument that the guarantee is about.

The [walk-through](google_workspace.md) explains the trusted module and the contracts.

{{ all_cases("google_workspace") }}
