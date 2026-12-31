# Email — all cases

Each case is a small program with the guarantees it states. Each is labelled with
the outcome to expect and the reason for it:

- **Expected: proves**. Every possible run keeps the guarantees.
- **Expected: rejected**. Some run would break a guarantee or a tool's
  precondition. These programs are wrong on purpose, so a rejection is the correct
  result. Jump to [cases that are rejected](#cases-that-are-rejected).
- **Expected: not checked**. The program uses Python that the checker does not
  support. See [cases outside the supported subset](#cases-outside-the-supported-subset).

Some cases also show what the checker prints. `proved!` is followed by what was proved:
a `guarantee` for each one stated, and an `assertion` for each precondition of a call.
`failed guarantee` means that a guarantee can be broken, and `failed assertion` that a
tool's precondition can be.

When the outcome depends on a value that a tool returns, the checker also prints a
counterexample. The email programs look nothing up, so they have none. This is the output for a program that
[emails the wrong column of a table](email-from-db-all-cases.md):

{{ checker_output("email-from-db", "wrong_column_fail") }}

After `Example:` is a query result for which the program breaks its guarantee.

The [walk-through](email.md) explains the trusted module and the contracts.

{{ all_cases("email") }}

## Programs for an approval policy

These two programs prove, because they promise nothing. They show how an approval
policy decides what to do with a proved program.

This one emails a stranger, so the policy asks a person:

{{ include_file("examples/email/cases/policy_ask.py") }}

This one emails a blocked address, so the policy rejects it without asking:

{{ include_file("examples/email/cases/policy_reject.py") }}
