# When a proof does not mean what it seems

A `clauz3` proof says that a program's declared effects stay inside the contract
you were shown. Two things can go wrong around it. The declaration can be false,
because the trusted layer has a bug or was written to deceive. Or the
declaration can be true and you can still approve something you did not intend,
because what you read was chosen to mislead you.

This page covers both, and says for each part whether `clauz3` checks it or
leaves it to people. It assumes the agent may have been taken over by text it
read; [Instructions are not controls](instructions-and-contracts.md) explains
how that happens.

## The trusted layer is wrong

The prover never runs the body of a trusted effect. It takes the author's word
for what a call does, so a mistake there is invisible in the proof. The author
is the [Trusted Layer Engineer](concepts.md#glossary), or TLE.

### The event is right and the body does more

This is the easiest mistake to make, because everything a reviewer sees in the
contract is correct. The stub below is kept in the test suite as a warning. It
is not part of any library, and you should not copy it.

{{ include_file("tests/fixtures/unsound_shell/unsoundtrusted/effects.py") }}

{{ include_file("tests/fixtures/unsound_shell/unsoundtrusted/contracts.py") }}

The contract compares the declared path with the approved path, which is the
right thing to compare. This program proves:

{{ include_file("tests/fixtures/unsound_shell/cases/extra_command_pass.py") }}

When it runs, the shell reads the path as part of a command and creates two
files, `note.txt` and `extra.txt`. Put `x; rm -rf ~` in the same place and the
proof still says that only `x; rm -rf ~` was written.

The fix is to never build a command out of text. `Path(path).write_text(text)`
would create one oddly named file, which is what the contract promised.

The same thing happens wherever a value is pasted into a language that something
else will interpret:

| Destination | What a value can do | Safe form |
| --- | --- | --- |
| Shell | add a second command | an argument list, with no shell |
| Command-line program | be read as an option, such as `--output=...` | put it after `--`, or refuse a leading `-` |
| SQL | add a clause or a statement | bound parameters; quote identifiers |
| URL | change the host, path or query | encode each part; compare against a prefix that ends the host with `/` |
| File path | climb out with `..`, or follow a symlink | refuse `..`; decide what to do about symlinks and say so |

Sometimes the extra reach cannot be removed. The bundled `web_fetch` library
follows redirects, so a request to an approved address can end up at another
one. Its contracts say so in the sentence you approve: "redirects are not
checked".

### The declaration or the name is wrong

- **The body does something it never declares.** It might write a log file
  elsewhere or call a second service.
- **The contract's name promises more than its logic.** A contract called
  `read_only` that forgets about deletion will prove programs that delete. The
  sentence on the approval card is written by the same author, so it can be
  wrong in the same way.
- **The name refers to nothing.** A program can be proved to touch only
  `"Dining Room"` when no such room exists. The effect has to raise when a name
  does not resolve; see
  [Avoid vacuous proofs](../how-to/vacuous-proofs.md#guarantees-over-external-identifiers).

### Rules for a trusted layer, and what checks them

| Rule | What checks it |
| --- | --- |
| Run programs with an argument list. Never use `shell=True`, `os.system` or `sh -c`. | `clauz3 lint` reports `CLZ001`, and this repository's tests apply it to every trusted file here. It reads the call as written, so it misses a command built in one place and run in another. Neither installing nor proving a library runs the linter. |
| Pass values to SQL, URLs and other programs as data. | Review only. |
| Refuse dangerous values with `@clauz3.requires`. | The prover checks it at each call, and it is checked again when the call runs. Whether the condition is strong enough is up to review. |
| Give each operation its own effect, with simple parameters. Never accept a free list of arguments. | Review only. The bundled `git`, `gh` and `rsync` effects do accept argument lists and refuse the known dangerous ones, so they need closer review than the rest. |
| Declare everything the body does. | Partly checked. If the author adds [`@deal.has` markers](../how-to/deal.md), `clauz3 lint` reports kinds of side effect they left out. It cannot tell which file was written. |
| Make contract names and descriptions match their logic. | Review, helped by pass and fail cases for each contract. |
| Raise when a name does not resolve. | Review and [runtime tests](../how-to/vacuous-proofs.md#test-it-at-run-time). |

Typed paths help with one of these problems and not the others.
`clauz3.FilePath` in a contract refuses `..`, empty segments, backslashes and
colons, so an approved path cannot climb out of its folder. It does accept
spaces, semicolons and `$`, because real file names contain them. It does not
make a value safe to paste into a shell.

[Differential testing](differential-testing.md) compares proofs with simulated
runs. It never calls an effect's body, so it does not find these bugs either.

If you did not write a library, the practical questions are who reviewed it and
which version you have. [Publishing trusted layers](../how-to/publish-layers.md#what-the-maintainer-guarantees)
lists what its maintainer is vouching for, and the
[registry](../registry.md) lists where libraries come from. A listing is not a
certificate that the bodies match their declarations.

## The proof is right and the reader is misled

Suppose the library is sound and the agent has been taken over. The attacker
knows the program will be held to its guarantees, so the thing left to attack is
your reading of them.

### Values that look like other values

The prover compares strings exactly. If the guarantee says `bob@example.com`,
sending to `bob@exarnple.com` (with `r` and `n` in place of `m`) is refused, as
is an address with a Cyrillic letter or a trailing space.

{{ include_file("examples/email/cases/lookalike_ascii_fail.py") }}

That protects you only when the guarantee holds the right address. If the agent
writes the wrong one in both places, the proof is correct:

{{ include_file("examples/email/cases/lookalike_approved_pass.py") }}

The approval card, in the browser and the terminal, puts a "Check this value"
warning beside a guarantee when one of its values:

- contains invisible, control or right-to-left override characters;
- mixes alphabets, as in a Latin word with one Cyrillic letter;
- uses styled forms of ordinary characters, such as full-width letters;
- starts or ends with a space, tab or line break;
- is longer than 100 characters;
- resembles another value in the same request, as `exarnple` resembles `example`.

The service works these out from the request itself, so the agent cannot remove
them. The card never shortens a value. For a long one the warning shows both
ends, because the end of a host name decides where it leads.

What it cannot do is recognise `bob@exarnple.com` on its own. That is a valid
address, and `clauz3` does not know who you meant. It also knows only the common
Cyrillic and Greek lookalikes, not every pair in Unicode: a dotless `ı` in place
of `i` gets no warning. Compare names, addresses
and amounts with a source other than the agent.

### True guarantees about the wrong thing

A program can carry three strong guarantees about reading files and none about
the email it sends. Everything on the card is true, and the email is the
problem.

[Coverage policies](../reference/coverage-policies.md) are the answer to this.
With a policy, the card shows a domain that was used without a guarantee, or the
prover refuses the program until a required one holds. They work only for
domains whose library has a policy. Among the bundled libraries, only `auth`
ships one. For any other domain the card does not mention the gap, and you have
to open the program source to see it. If you rely on a library that can send,
pay or delete, add a policy for it.

### Too many approvals

People stop reading prompts. Anthropic
[reported](https://claude.com/resources/articles/auto-mode-default-in-claude-code)
in 2026 that Claude Code users approve 97% of permission prompts. In its test
with 1,053 paid testers, one prompt was replaced by a clearly dangerous command,
and 13.6% of the testers caught it. The rate fell as sessions went on. An
attacker can use this by sending many good proposals and then a slightly weaker
one.

One contract for a whole program means fewer decisions than one prompt per
action, and [remembered decisions](../how-to/approval-service.md#remember-decisions-across-sessions)
take the routine ones off your screen. A remembered decision applies only to a
matching request, so a weaker contract comes back to you. `clauz3` does not
compare a request with the ones you approved before it, so it will not tell you
that this contract is weaker than the last.

### Words that disagree with the contract

The agent also writes the chat message, the comments in the program and the name
of the function it runs. None of that is checked. "I'll only email Bob" can sit
above a contract that allows anyone.

On the card, read the guarantee and its literal values. The sentence below each
one comes from the library's own
[template](../reference/contract-descriptions.md), filled in with those values,
and the agent cannot change it. When the service cannot verify a request, the
card says that the resolved identity was not recorded.

## What to take from this

Before relying on a library, ask who checked that its bodies do only what they
declare. Before approving a request, check the literal values and ask what the
program touches that no guarantee mentions. And keep a second barrier for
damage you could not undo: `clauz3` is
[not a sandbox](faq.md#does-it-sandbox-the-code-or-stop-it-doing-arbitrary-things).
The [malicious-repo guide](../how-to/malware-repo-defense.md) shows contracts and
confinement used together.
