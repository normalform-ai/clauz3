# A rule language for approval policies

Status: design and prototype, 2026-12-10. The prototype is
`clauz3.approvals.rules`; `clauz3 policy-compile` checks a rule file, and
`clauz3 policy-check` and `clauz3 approval-service` accept a `.rules` file
wherever they accept a JSON policy.

## Summary

An approval policy decides a request as **Permit**, **Deny**, or **Ask**. The
JSON format ([approval-policies.md](../todos/approval-policies.md)) holds
*ground* rules: each clause is a contract expression with literal arguments,
such as `pol.only(['bob@example.com'])`. This note generalises it to a small
Datalog language:

- a rule's head is `permit` or `deny`;
- its body joins **user relations** (finite tables of facts the user writes,
  such as a contacts list) with one **contract literal**, `proves(...)` for a
  permit and `not proves(...)` for a deny;
- variables range over the user's facts only, and a set term `{X | p(X)}`
  turns a relation into a finite list a contract can test membership in;
- facts are written inline, or loaded from a CSV or TSV file with
  `facts colleague(str) from "colleagues.csv" with header.`;
- a permit may name, with `within [...]`, the only kinds of action (event
  classes or effect relations) a program it approves may perform. Such a
  permit is a standing **grant** that other programs can safely reuse
  ([Grants](#grants-approvals-other-programs-can-reuse)).

A rule file compiles, by grounding, to the existing JSON form. Evaluation is
then the existing entailment check, unchanged, so a Permit is sound by the
same argument as today, which is Theorem 1 of the manuscript applied once per
ground clause. The rule layer adds no quantifier to any solver query.

```prolog
use tennis = cz3tools.tennis.trusted.contracts.

weekend("saturday").  weekend("sunday").
contact("pat@example.com").  contact("sam@example.com").
blocked("ceo@example.com").

deny avoid_blocked "cannot prove a blocked address is never emailed" :-
    blocked(A),
    not proves(tennis.never_email(A)).

permit weekend_court "one weekend court at most $40, emailing only contacts"
    within [tennis.Slots, tennis.Book, tennis.Email] :-
    proves(tennis.max_bookings(1),
           tennis.max_price(40),
           tennis.on_days({D | weekend(D)}),
           tennis.only_emails({A | contact(A)})).
```

## Three layers: vocabulary, instance data, axioms

clauz3 already has the shape of an ontology-backed system, and the rule
language fits it best when that shape is named. We borrow the TBox/ABox split
from description logics for the division between schema and data. We do
**not** claim OWL semantics; the differences are listed at the end of this
section.

**Terminology (TBox).** The trusted layer supplies the vocabulary.

- *Event classes* form a told hierarchy. `class Delete(Write)` asserts
  `Delete ⊑ Write`, and a relation over `Write` covers every `Delete`
  ([events](../reference/events.md)). The hierarchy is what lets one class
  cover many tools: `read_file`, `grep` and `copy` all perform `Read`.
- *Tools* (trusted functions) are classes of calls. `@performs` declares which
  events a call of the tool performs, with the call's arguments as the events'
  fields. The fields are data properties.
- *Contracts* are parameterised **defined classes of runs**.
  `max_price(40)` names the class of finite traces in which every `Book` event
  has `slot.price ≤ 40`; `on_days(["saturday", "sunday"])` the class in which
  every booking's day is in that set.

**Instance data (ABox).** Two kinds of assertion appear, from different
sources.

- A *trace*, the instance data of one execution: a run, the events it
  performed, their classes and field values. Traces come from the runner; the
  prover reasons about all the traces a program can produce.
- *User facts*, such as `contact("pat@example.com")`: ground assertions about
  the user's world, written by the policy admin and never taken from the
  agent's program.

**Axioms.** A program `P` denotes the class `Runs(P)` of traces its accepted
executions can produce. A guarantee `@clauz3.guarantee(C)` is the axiom
`Runs(P) ⊑ C`, and proving it is checking that subsumption, which the prover
decides by SMT over the supported contract fragment. An approval rule is a
second-order statement over these axioms: *permit `P` if `Runs(P) ⊑ φ` for
some acceptable class `φ` the user's facts describe*. Permit is a subsumption
query, Deny is the failure of one, and Ask is everything else.

How this differs from OWL:

- **Closed, finite traces.** A contract is checked against a finite trace
  under closed-world reading: `count() ≤ 1` and `all(...)` mean exactly what
  they say about the recorded events. This is model checking of integrity
  constraints, nearer to SHACL than to OWL entailment.
- **Told, not inferred, event subsumption.** The event hierarchy is the
  Python class hierarchy. No reasoner classifies event classes.
- **Beyond DL expressivity.** Counts, sums, `distinct`, string operations and
  arithmetic in contracts go outside any decidable DL; the
  [OWL mapping todo](../todos/owl-dl-mapping.md) explores the fragment that
  does map.
- **User facts are closed-world Datalog.** A relation holds exactly the facts
  listed or derived, which is what a user means by "my contacts".

`Runs(P) ⊑ C` is an informal reading. The formal statement is Theorem 1: an
**OK** verdict for `C` means every covered execution's trace satisfies `C`.

## Surface syntax

The rule file is Datalog-like text (`.rules`). A rule with a decision head and
a conjunctive body *is* a Horn clause, and Datalog is the familiar notation for
it, from Prolog, Soufflé, Rego's Datalog lineage, and the rule fragments of
the ontology world (SWRL, OWL 2 RL). Its semantics, least models and range
restriction, are textbook. SQL was the alternative: it handles the user tables
well but has no natural place for `proves`, set comprehensions read as clumsy
correlated subqueries, and a policy is a set of rules rather than a query.
JSON remains the compiled interchange form, and `clauz3 policy-compile` prints
it.

```ebnf
policy     ::= statement*
statement  ::= use | fact | facts | derivation | decision
use        ::= "use" ALIAS "=" MODULE "."
fact       ::= relation "(" [const {"," const}] ")" "."
facts      ::= "facts" relation "(" type {"," type} ")" "from" STRING
                   ("with" | "without") "header" "."
type       ::= "str" | "int" | "float"
derivation ::= atom ":-" atom {"," atom} "."
decision   ::= ("permit" | "deny") NAME [STRING] [within] ":-" literal {"," literal} "."
within     ::= "within" "[" [KIND {"," KIND}] "]"
literal    ::= atom | "proves" "(" call {"," call} ")"
                    | "not" "proves" "(" call {"," call} ")"
atom       ::= relation "(" [simple {"," simple}] ")"
call       ::= ALIAS "." NAME {"." NAME} "(" [term {"," term}] ")"
term       ::= simple | "[" [term {"," term}] "]" | "{" VAR "|" atom {"," atom} "}"
simple     ::= const | VAR
const      ::= STRING | NUMBER
KIND       ::= ALIAS "." NAME
```

`VAR` starts with an upper-case letter or `_` (the Prolog convention), and a
bare `_` is anonymous: each occurrence is a distinct variable. `relation`,
`ALIAS` and `NAME` start lower-case. In a string, a backslash takes the next
character literally (`\"`, `\\`); there are no other escapes. `%` begins a
comment. The optional string after a decision's name is its reason, shown to
the user. `facts` is a reserved word; `from`, `with`, `without` and `header`
are keywords only inside a `facts` directive. `within` is a keyword only between
a permit's name (or reason) and its `:-`.

### Facts from a file

A `facts` directive loads one relation from a data file, one fact per row:

```prolog
facts colleague(str) from "colleagues.csv" with header.
facts limit(str, int) from "limits.tsv" without header.
```

- **Columns.** The parenthesised list declares the relation's arity and each
  column's type, in the style of a Soufflé `.decl`. Every row, including the
  header, must have exactly that many columns.
- **Types.** `str` keeps the cell verbatim, but a cell with leading or
  trailing whitespace is refused rather than trimmed, so `" bob@x"` never
  silently becomes a different address. `int` and `float` cells must match the
  same number syntax as an inline fact (`-?\d+`, `-?\d+(\.\d+)?`) and are
  read as numbers.
- **Format.** The file's suffix picks the delimiter: `.csv` is
  comma-separated, `.tsv` tab-separated (case-insensitive; no other suffix is
  accepted). Quoting follows Python's `csv` module in strict mode, and the
  file must be UTF-8. A leading byte order mark, which spreadsheets write, is
  dropped rather than read into the first cell.
- **Header.** Header handling is never guessed: `with header` skips the first
  row (which must still have the declared number of columns, and must exist),
  and `without header` reads every row as a fact. A header's cell text is not
  checked; it is documentation for whoever edits the file.
- **Paths** are relative to the folder of the rules file, as given (a
  symlinked rules file finds its data beside the link). An absolute path or
  one with a `..` part is refused, so a policy's data stays in or below its
  folder. A rule text compiled without a file (for example in a test) cannot
  use `facts`.
- **Merging.** Loaded rows join any inline facts of the same relation, and
  several `facts` directives may load the same relation; the relation is
  their union. A relation that only a `facts` directive defines is defined
  for static rule 3.

### Static rules

A file that breaks any of these is refused at load time, before any request is
seen.

1. **Shape.** A `permit` body has one or more `proves(...)` literals and no
   `not proves`; several are merged into one conjunction. A `deny` body has
   exactly one `not proves(...)` and no `proves`. A decision body needs at least
   one contract literal, so no rule can permit unconditionally.
2. **Range restriction (safety).** Every variable in a contract argument
   occurs in a user atom of the same body. Every variable in a derivation's head
   occurs in its body. A set term's variable occurs in its own body and is not
   already bound by the rule body, so `{A | contact(A)}` always means the whole
   set.
3. **Defined, consistent relations.** Every relation used has at least one
   fact, `facts` directive or derivation, and is always used with the same
   arity. Facts are ground.
4. **Declared vocabulary.** Every contract call and every `within` kind
   starts with a `use` alias. Aliases and decision names are unique.
5. **Grants are permits.** Only a `permit` may have `within`, and each kind
   is exactly `alias.Name`. `within []` is allowed: it grants nothing, so
   only a program with no trusted calls reuses it.

User atoms in a body are positive, and derivations contain only user atoms,
so the user part is positive Datalog with no recursion through `proves`.

## Semantics

### The user model

Let `F` be the facts, inline and loaded from files, and `R` the
derivations. The **user model** `M` is the
least model of `F ∪ R`, computed bottom-up. It exists and is finite because
positive Datalog over a finite set of constants has a unique least fixpoint.
For a body's user atoms `B`, `Sol(B)` is the set of substitutions `θ` from
`B`'s variables to constants such that `M ⊨ Bθ`; it is finite.

A set term `{X | B'}` under `θ` denotes the finite set
`{ c | ∃θ' ⊇ θ. θ'(X) = c ∧ M ⊨ B'θ' }`, rendered as a sorted list literal.
Variables of `B'` other than `X` that `θ` does not bind are existential, so
`{A | member(G, A)}` with `G` bound collects one group's members.

### The proves oracle

For a program `P` and a ground conjunction of contracts `φ = c₁ ∧ … ∧ cₙ`,
`proves_P(φ)` holds when the prover, given `P` with each `cᵢ` conjoined as an
extra guarantee, returns **OK** for every obligation of the target. This is
the existing `_entails_all`; it can also be **undetermined** (the clause does
not resolve, the prover errors).

`proves_P` under-approximates semantic entailment: by Theorem 1,
`proves_P(φ)` implies that every covered execution's trace satisfies `φ`. The
converse fails when the prover is incomplete, for instance on a conservative
framed aggregate.

### Decisions

For a decision rule `r` with user atoms `B_r` and contract conjunction
`φ_r`:

- a **deny** rule fires on `P` if `∃θ ∈ Sol(B_r). ¬proves_P(φ_r θ)`;
- a **permit** rule fires on `P` if `∃θ ∈ Sol(B_r). proves_P(φ_r θ)`; with
  `within K`, if `∃θ ∈ Sol(B_r). proves_P(φ_r θ ∧ none_outside(K))`
  ([Grants](#grants-approvals-other-programs-can-reuse)).

The decision for `P` is:

1. **Deny** if some deny rule fires;
2. otherwise **Ask** if some deny rule was undetermined;
3. otherwise **Permit** if some permit rule fires;
4. otherwise **Ask**.

Deny overrides Permit, and anything undecided becomes Ask. Step 2 is what
makes "deny overrides" hold under failure: a deny rule that could not be
evaluated might have fired, so no permit may override it. (The prototype adds
this step to `policy.py`. Before it, an undetermined deny was skipped and a
permit could still fire. The manuscript's text, "a clause that cannot be
evaluated falls through to a human", already describes the corrected
behaviour.)

### Loading fact files: fail closed, audited

Fact files are read when the rules are loaded, before any request is seen.
Loading is all or nothing:

- a missing file, a file the CSV reader rejects, a row with the wrong number
  of columns (a blank line is a row with none), an `int` or `float` cell that
  is not a number, or a `with header` file with no rows at all is a load
  error, reported like a syntax error. A policy never loads with silently
  fewer facts.
- a file that loads with zero facts is not an error, since an empty blocked
  list is legitimate, but `clauz3 policy-compile` warns about it, as it does
  about a decision rule with no solutions. A permit whose set term ranges over
  an empty relation still compiles: `only({A | colleague(A)})` becomes
  `only([])`, which only a program that sends no email entails.

The compiled policy lists every file it read under `fact_files`, with the
relation, the path as written, the number of rows and the SHA-256 of the
file's bytes:

```json
"fact_files": [
  {"relation": "blocked/1", "path": "blocked.csv", "sha256": "7e4a…", "rows": 2},
  {"relation": "colleague/1", "path": "colleagues.csv", "sha256": "a861…", "rows": 2}
]
```

so a decision can be traced to the exact data it was grounded against.
`policy-compile` prints this list.

The approval service keeps the loaded policy in memory, with the SHA-256 of
every file it came from (the rules or JSON file itself, and each fact file).
Before each request it rehashes them. If any changed, it **refuses** the
request with HTTP 503 until it is restarted; it neither reloads nor decides
against the stale snapshot. Each automatic decision records these
`policy_sources` (path and hash) beside the rule that fired.

It does not reload, on purpose. Fact files are approval authority exactly as
the rules file is: adding a row to `colleagues.csv` widens what is permitted
without a human, and deleting one from `blocked.csv` disables a deny. A hot
reload would let an edit to either take effect on the next request, so an
agent able to write the file could approve its own program. Instead:

- `clauz3 start --policy FILE.rules` loads the policy at start and treats every
  fact file it reads as a protected path, like the policy itself: in a
  workspace-edit session the editor refuses to write it and the bridge
  refuses proofs and approvals after a native change;
- the session's selection fingerprint includes the fact files (`policy
  facts`), so `clauz3 resume` refuses once one changed;
- keep fact files outside the agent's writable scope, with the same operator
  ownership as the rules file. To change them, edit and restart.

## Reduction to the existing entailment check

Compilation grounds each decision rule against `M`.

- A **permit** rule compiles to one JSON `auto_approved` rule per distinct
  ground conjunction `φ_r θ`, `θ ∈ Sol(B_r)`, each carrying the rule's
  `within` kinds unchanged (kinds have no variables). The existing evaluator tries
  every approve rule and fires on the first that is entailed, which is the
  existential in the definition.
- A **deny** rule compiles to a single `auto_rejected` rule whose
  `unless_proven` list is the union of every `φ_r θ`. Entailment of a
  conjunction is the conjunction of entailments, so

  `∃θ. ¬proves_P(φ_r θ)  ⟺  ¬ ∧_θ proves_P(φ_r θ)  ⟺  ¬proves_P(∧_θ φ_r θ)`.

  This is why a deny body has exactly one `not proves`: with two,
  `¬proves(φ) ∧ ¬proves(ψ)` is not a single entailment test.
- One `unless_proven` rule is one prover call. The price is precision under
  failure: if one instance is provably not entailed and another makes the
  prover error, the per-instance definition gives Deny but the single call is
  undetermined and gives Ask. Both are fail-closed. Compiling a deny per
  instance would restore the exact reading at one prover call per instance.
- A rule with no solutions compiles to nothing. For a permit this is the
  empty disjunction; for a deny, the empty conjunction is trivially entailed,
  so the rule never fires.

The second equivalence uses that `proves_P` is conjunctive: OK on `P` plus
`φ ∧ ψ` holds exactly when OK on `P` plus `φ` and OK on `P` plus `ψ` both hold.
That is true of the conjoin-and-re-prove mechanism because each conjoined
guarantee is its own obligation over the same givens `G`: the obligations for
`φ ∧ ψ` are the union of the obligations for `φ` and for `ψ`.

Compilation happens once, at load time, from facts that do not depend on the
request. Fact files are read at that same moment, so the grounding is a
snapshot of the files as they were when the policy was loaded. The compiled policy is plain JSON policy data and is evaluated by
`evaluate_policy` with no new code path.

## Soundness

**Proposition (Permit soundness).** Assume (A1)–(A4) and that every contract in
the vocabulary used by the rule file is a supported value-level
relation-algebra contract. If the policy returns Permit for `P` by permit rule
`r`, there is a substitution `θ` with `M ⊨ B_r θ` such that every execution of
`P` covered by Theorem 1 has a trace satisfying `φ_r θ`.

*Proof.* Permit by `r` means the compiled rule for some `θ ∈ Sol(B_r)` fired,
that is, the prover returned OK for every obligation of `P` with each clause
`cᵢθ` of `φ_r θ` conjoined. Each `cᵢθ` is a ground contract of the
vocabulary, so Theorem 1 applies to its obligation and gives that every
covered execution's trace satisfies `cᵢθ`. The trace therefore satisfies the
conjunction. `θ ∈ Sol(B_r)` by construction of the grounding. ∎

The rule language contributes only the grounding, a finite computation over
user facts, and the claim that a ground body is a conjunction of ground
contracts. Theorem 1 is reused unchanged, once per conjunct.

**Deny needs no theorem.** A deny fires when the prover fails to return OK,
which includes counterexamples, solver unknowns and imprecise encodings. A
wrong deny is a false rejection, which is safe. The prototype denies on any
non-OK conclusion. The manuscript says `auto_rejected` fires on a conclusive
FAIL; the two should be reconciled, and the conservative reading (any non-OK)
is the one implemented today.

**Deny overrides Permit.** By the decision order. With the undetermined-deny
step, no Permit is issued while a deny rule's outcome is unknown.

**Monotonicity (determinate evaluations).** Write Deny < Ask < Permit. If
`proves_P(φ)` implies `proves_P'(φ)` for every ground `φ`, and every rule is
determinate on both programs, then the decision for `P'` is at least the
decision for `P`. Permit rules use `proves` positively and deny rules
negatively, so a program that proves more can only lose denials and gain
permits. Adding facts is not monotone in the same direction: more `blocked`
facts strengthen a deny and more `contact` facts weaken a permit, which is the
intended reading of each table.

**Scope.** These claims inherit everything Theorem 1 assumes. A rule that
uses a fluent contract also needs (A5)–(A6); a structural `ColumnRef` clause
stays an implementation check outside the theorem, exactly as in a JSON
policy.

## Grants: approvals other programs can reuse

### The problem

The Permit proposition above says that the program's trace satisfies `φ_r θ`
and nothing more. A card such as "every email goes to Pat" stays true of a
program that also books a court: the booking is in the trace, closed world and
all, but the email predicate says nothing about it. For one program that a
person approves, that is harmless, because the card lists every effect the
program can reach. A permit rule is different. It approves **every** program
that entails its clauses, including programs its author never saw, so its
clauses also have to say what those programs must not do.

Today a policy admin closes the hole by hand. The Orca worker policy in
`clauz3-tools-agents` (described [below](#example-the-orca-exclusions)) adds a
`no_*` clause for every effect of every other layer a session might select,
and the manuscript's case study notes that a program pairing `worker_done`
with a merge would otherwise be auto-approved. Every newly installed library
means another exclusion.

### Definition

A **grant** is a pair `(K, C)`:

- `K`, the **kinds**, a finite set of event classes and effect relations of the
  trusted layer. An event class `D` covers itself and its subclasses; an effect
  relation `effect(f, g)` covers the calls of `f` and `g`.
- `C`, the **constraint**, a ground conjunction of contracts: exactly the
  `proves(...)` conjuncts of today's permit rules.

A trusted call is **within** `K` when an effect relation in `K` names its
function, or when the function declares at least one event (`@performs`) and
every event it declares is of a class in `K` or a subclass of one. Whether a
call is within `K` depends only on its function's declarations, never on the
arguments. So the calls outside `K` are the calls of a fixed set of functions,
`K̄`, and "no call outside `K`" is an ordinary `empty` contract over that set:

```python
from clauz3.events import outside

outside(Email).empty()           # every trusted call sends email
outside(Email, Lookups).empty()  # ... or is a lookup (an effect relation)
```

`outside(*kinds)` is `clauz3.events.Complement`, a relation like `Read` or
`effect(book)`, so a trusted layer can also state the closure as a `@contract`.
It reuses the existing `EmptySpec`: each reachable call outside `K` contributes
the clause "this call is not reached", under the call's own path condition and
loop quantifiers, so a call outside `K` behind a branch that cannot be taken
does not count.

A program `P` **reuses** the grant when the prover shows both halves:

1. `P` makes no call outside `K` (`outside(*K).empty()`), and
2. `P` entails `C`.

### Soundness

**Corollary (grant reuse).** Assume what the Permit proposition assumes. If
`P` reuses `(K, C)`, every execution of `P` covered by Theorem 1 has a
concrete trace `M` in which every trusted call is within `K` and which
satisfies `C`. Because the trace is closed-world, every action the run takes
at the trusted layer's abstraction is a call in `M`, so the run does nothing
outside `K`.

*Proof.* Reuse means one prover call returned OK for every obligation of `P`
with `C`'s conjuncts and `outside(*K).empty()` conjoined. `K̄` is a set of
function identities, so `outside(*K).empty()` is the `empty` primitive over a
relation of function identities: a supported value-level contract. By Theorem
1 applied to its obligation, no occurrence of the projected trace has a class
in `K̄`. Each call contributes its call event, whose class is its function, so
no call of `M` is of a function in `K̄`; every call is within `K`. Theorem 1
applied to each conjunct of `C`, as in the Permit proposition, gives `M ⊨ C`.
∎

The point of the corollary is that the guarantee no longer depends on the
program. Every program that reuses `(K, C)` has its traces in the same set,
"calls within `K`, satisfying `C`", so a person approving the grant judges
that set once, and any program the service later admits under it stays
inside it.

### What happens when a tool is installed

- **Its events fall under classes in `K`.** It is covered automatically, and
  `C` constrains it, because a contract over a class reads its subclasses
  too. This needs `C` to be written over the event class, which the service
  [checks](#clauses-over-an-authorized-event-class). A `send_newsletter` tool performing `Newsletter(Email)` reuses an email
  grant, and a newsletter to someone other than Pat still fails
  `only_emails([...])`.
- **It introduces a new event class, or declares no events.** Its calls are
  outside `K`, so `outside(*K).empty()` fails, the permit does not fire, and
  the request goes to **Ask** (or is denied by a deny rule). Installing a tool
  never widens a grant, except through subclassing an authorized class.
- **It is named only by its effect relation.** An effect kind names tools,
  not kinds of action, so a new tool is never covered by one. Prefer event
  classes in a grant that should survive new tools; use effect kinds for tools
  that declare no events (the tennis layer's three effects, `gh`).

Subclassing is trusted, like `@performs`: a trusted layer that declares
`class Wire(Email)` puts wire transfers inside every email grant. Review event
hierarchies with the effects that perform them.

### Clauses over an authorized event class

A contract over `effect(send_email)` selects calls by function. If `K`
contains the event class `Email`, a tool installed later that performs `Email`
is within `K`, but such a contract says nothing about its calls. So:

> If `K` contains an event class `D`, no clause of `C` may read `effect(f)` for
> a function `f` that performs `D` or a subclass of it, or a
> [fluent](../reference/fluents.md) that such an `f` updates.

A fluent's value depends on each tool declaring its own updates, and a tool
installed later need not declare any.

A rule that breaks this does not fire for any program, so the request goes to
Ask, and the service prints the clause and the fix:

```text
grant clause mail.only(['pat@example.com']) reads effect(send_email), but
'within' authorizes the event class Email, which send_email performs. Another
tool that performs Email would be authorized and not constrained by this
clause. Write the contract over Email (such as Email.all(...)), or authorize
effect(send_email) in 'within' instead of Email.
```

Every part of every clause is checked, so another clause over `Email` does not
excuse one over `effect(send_email)`, and neither does naming both in
`within`. These are accepted:

- `effect(f)`, or a fluent `f` updates, when `f` performs no class in `K`, as
  for `gh.Gh` below;
- `effect()`, which reads every call, including a later tool's;
- effect relations in both `within` and the clauses, since then no later tool
  is covered.

The check needs the trusted layer, so it runs when a request is evaluated
(`clauz3 policy-check` shows it), not in `policy-compile`. A trusted layer's
own `ContractSpec` subclass must implement `tools_read`, or a rule that uses it
with an event class is refused too.

The check does not require the clauses to constrain every class in `K`. These
load without a diagnostic, and are easy to write by mistake:

- `within [mail.Email]` with clauses only over a subclass such as `Newsletter`
  leaves every other email unconstrained;
- `within [mail.Newsletter]` with a clause over `effect(send_email)`, which
  performs `Email`, says nothing about newsletters: `send_email` is outside `K`.

### Syntax

A permit names its kinds after its name and reason:

```prolog
use mail = cz3tools.errands.trusted.contracts.

permit email_pat "every email goes to Pat" within [mail.Email] :-
    proves(mail.only_emails(["pat@example.com"])).
```

Each kind is `alias.Name` (static rule 5): an attribute of a `use` module
that is an event class or an effect relation. It is resolved when a request is
proved, in the selected trusted layer, like a clause; a name that is neither
makes the rule undetermined, so the request goes to Ask. An event class that
no tool of the layer performs is accepted without a diagnostic, since a grant
may name a kind before any tool performs it; it simply covers no calls. A kind has no
variables and is the same for every grounding, so the compiled JSON rule
carries it unchanged:

```json
{
  "name": "email_pat",
  "decision": "auto_approved",
  "reason": "every email goes to Pat",
  "within": ["mail.Email"],
  "when_proven": ["mail.only_emails(['pat@example.com'])"]
}
```

`within` sits in the head, not the body, because it is not a test over user
facts: it says what the decision covers ("permit ... within ..."). It is not a
`proves(...)` call either. A clause must be a registered `@contract` of the
trusted layer with literal arguments (the guarantee grammar), and the
complement is a function of the policy's kinds, not of a contract the layer
wrote. Keeping `K` separate also lets the service warn about rules without
it.

### How the policy engine checks it

For a rule with `within`, `_entails_all` expands each `alias.Name` through the
policy's imports and passes the names to `prove_text(..., grant=[...])`. The
prover resolves them in the selected layer and adds one obligation to the
target's theorem, `grant: no calls outside {...}`, built from
`outside(*K).empty()`. It is the same prover call that checks `C`, so a grant
costs no extra call. Before proving, it refuses a clause that reads a tool
where `K` authorizes its event class. Deny rules are unchanged.

### Permit rules without `within`: kept, with a warning

A permit rule without `within` keeps working, and every load of the policy
(`policy-compile`, `policy-check`, `approval-service`, `start`) prints, per
rule:

```text
warning: permit rule 'auto-pass-internal' has no 'within' kinds: it approves
any program that proves its clauses, whatever else the program does
```

It is not rejected, for three reasons.

1. **It is still sound for what it says.** Such a rule is the grant `(⊤, C)`,
   where `⊤` covers every call, and the corollary specializes to the Permit
   proposition. The rule never permits a program that breaks `C`; it only
   permits programs that do more than `C` mentions.
2. **The operator already bounds the vocabulary.** A request is evaluated only
   in an operator-authorized layer (`authorized_layers`), so a rule without
   `K` approves programs over that layer's tools only. That is a coarse `K`,
   and it is exactly the one the Orca policies document ("only for sessions
   that select agents/core, agents/orca and gh alone").
3. **Rejecting would break deployed policies at the next restart** (the Orca
   bot and worker policies among them), while gaining nothing until they are
   rewritten; the warning names each rule to rewrite.

A strict mode that refuses such rules is future work.

### Example: the Orca exclusions

`cz3tools/agents/orca/worker-approval-policy.json` in `clauz3-tools-agents`
auto-approves routine worker mail with one rule of eight clauses:

```json
"when_proven": [
  "orca.only_to_coordinator()",
  "orca.no_inspection()",
  "orca.only_report_types([\"status\", \"escalation\", \"question\"])",
  "orca.protocol_messages_at_most(3)",
  "git.no_git()",
  "git.no_push()",
  "fs.no_reads()",
  "fs.read_only()"
]
```

Only two of them constrain what the rule is for. The other six are
exclusions: `only_to_coordinator` is `Delegate`, `OrcaDeny` and `BotWrite`
empty; `no_inspection` is `OrcaInspect` empty; and the `git` and `fs` clauses
rule out two other libraries a worker session selects. The rule's reason
carries the rest of the list as an instruction to the admin: "Only for
sessions that select agents/core, agents/orca, git and filesystem alone: add a
clause for every effect of any other selected layer." The bot policy is the
same shape: `orca.read_only()` is four `empty` clauses, and the rule is valid
only for sessions that select `agents/core`, `agents/orca` and `gh` alone.

As grants, the kinds say what each rule covers and everything else is outside:

```prolog
use orca = cz3tools.agents.orca.trusted.contracts.
use ev = cz3tools.agents.orca.trusted.events.
use gh = cz3tools.gh.trusted.contracts.

% Worker: read its own task and mail its own coordinator, nothing else.
permit orca_routine_protocol "routine Orca worker mail"
    within [ev.TaskRead, ev.CoordinatorMessage] :-
    proves(orca.only_report_types(["status", "escalation", "question"]),
           orca.protocol_messages_at_most(3)).

% Bot: look at workers, tasks and items, and run read-only gh commands.
permit bot_reads "read-only bot work"
    within [ev.OrcaInspect, ev.TaskRead, ev.BotItemList, ev.BotItemRead, gh.Gh] :-
    proves(gh.read_only()).
```

`CoordinatorMessage` covers `Report`, `WorkerDone`, `Question` and `Reply`,
its subclasses. A hand-off (`Delegate`), a denied prompt, a bot write, an
inspection, any `git`, `filesystem` or other library's call: each is outside
the worker's kinds, so a program pairing `worker_done` with a merge goes to a
person, whichever library performs the merge, with no clause naming it. In the
bot rule, `gh` declares no events, so it is authorized by its effect relation
`gh.Gh` and `gh.read_only()` constrains its arguments. The "only for sessions
that select ..." caveat disappears from both reasons. A future Orca tool whose
event subclasses `CoordinatorMessage` is covered by the worker rule and bound
by `protocol_messages_at_most(3)`; one with a new event class goes to Ask.

This repository does not change the Orca policies; the rewrite above belongs in
`clauz3-tools-agents`. `tests/test_grant_reuse.py` checks the same pattern on a
small layer: an email grant stops permitting a program that also books a
court, covers a later tool whose event subclasses `Email`, and sends a later
tool with a new event class to Ask.

### For the manuscript

`docs/design/grant-reuse-paper.tex` states the definition, the corollary and
its proof in the manuscript's notation (Definitions `def:projection`,
`def:sat` and `def:decision`, Theorem `thm:sound`), with the worked example.

## Decidability and cost

- **User model.** Positive Datalog without function symbols: decidable,
  polynomial in the number of facts for a fixed rule file. The prototype uses
  naive bottom-up evaluation, which is adequate for hand-written tables.
- **Grounding.** `|Sol(B_r)|` is at most `|adom|^k` for `k` variables in the
  body, where `adom` is the set of constants in the facts. It is finite and is
  computed once per policy load.
- **Prover calls.** One per permit instance, plus one per deny rule, per
  request; each in the prover's own fragment. The rule layer adds no
  quantifier and no disjunction to any solver query. A set term becomes a
  finite list literal, and an existential variable becomes separate queries.
  Whatever is decidable for a JSON clause stays decidable here.

## Two ways to quantify

Rules quantify over the user's finite facts. Contracts quantify over the
events of a trace. The two meet in two different ways, and the choice matters.

**A variable** is existential over the rule: `contact(A), proves(only_email(A))`
permits a program that provably emails only Pat, or one that provably emails
only Sam. It does **not** permit a program that emails Pat or Sam depending on
data, because neither instance is entailed:

```text
∃A ∈ contacts. P ⊢ only_email(A)   is stronger than   P ⊢ ∃A ∈ contacts. only_email(A)
```

**A set term** pushes the quantifier into the contract as a membership
predicate: `proves(only_emails({A | contact(A)}))` compiles to
`only_emails(['pat@example.com', 'sam@example.com'])`, the class of traces in
which *every* email goes to *some* contact. It accepts the data-dependent
program.

A set term needs the trusted layer to offer a set-valued contract; the rule
language cannot quantify over trace events itself, and that division keeps
the solver queries those the trusted layer engineer wrote. The prototype adds
`on_days`, `only_emails` and `never_email` to the tennis vocabulary for the
example below.

## Worked examples

### Tennis: a weekend court under $40, emailing a contact

The rule file at the top of this note is `examples/tennis/approval.rules`.
`clauz3 policy-compile examples/tennis/approval.rules` prints:

```json
{
  "version": 1,
  "imports": {"tennis": "cz3tools.tennis.trusted.contracts"},
  "rules": [
    {
      "name": "avoid_blocked",
      "decision": "auto_rejected",
      "reason": "cannot prove a blocked address is never emailed",
      "unless_proven": ["tennis.never_email('ceo@example.com')"]
    },
    {
      "name": "weekend_court",
      "decision": "auto_approved",
      "reason": "one weekend court at most $40, emailing only contacts",
      "within": ["tennis.Slots", "tennis.Book", "tennis.Email"],
      "when_proven": [
        "tennis.max_bookings(1)",
        "tennis.max_price(40)",
        "tennis.on_days(['saturday', 'sunday'])",
        "tennis.only_emails(['pat@example.com', 'sam@example.com'])"
      ]
    }
  ]
}
```

Take a program that states **no guarantees** and books the first slot under
$30 on a given day, then emails one address and stops
(`tests/test_approval_rules.py::test_tennis_rules`):

| Day, recipient | Decision | Why |
| --- | --- | --- |
| saturday, pat | Permit | entails all four clauses of `weekend_court` |
| sunday, sam | Permit | the same rule; the set term covers both days and contacts |
| monday, pat | Ask | `on_days([...])` is not entailed; nothing is denied |
| saturday, stranger | Ask | `only_emails([...])` is not entailed |
| saturday, ceo | Deny | `never_email('ceo@example.com')` is not entailed |

The `$30` the program checks entails the `$40` the rule asks for: entailment,
not text matching, connects them.

A budget can be a fact rather than a literal, which keeps the numbers the user
edits in one table:

```prolog
budget(40).
permit weekend_court :-
    budget(B),
    proves(tennis.max_bookings(1), tennis.max_price(B),
           tennis.on_days({D | weekend(D)}), tennis.only_emails({A | contact(A)})).
```

### Email: a deny list loaded from files

`examples/email/approval.rules` restates `approval-policy.json`, keeping its
two address lists in `blocked.csv` and `colleagues.csv` beside it (each a
one-column CSV with an `address` header):

```prolog
use pol = cz3tools.email.trusted.contracts.

facts blocked(str) from "blocked.csv" with header.
facts colleague(str) from "colleagues.csv" with header.

deny deny_blocked_recipients "the program cannot prove it never emails a blocked address" :-
    blocked(A),
    not proves(pol.recipient_at_most(A, 0)).

permit auto_pass_internal "bounded, unique, internal-only email"
    within [pol.Email] :-
    proves(pol.only({A | colleague(A)}),
           pol.unique_recipients(),
           pol.at_most(10)).
```

"Deny any request that cannot prove it never emails `ceo@example.com`" is one
row of `blocked.csv`, and the deny rule compiles to one
`unless_proven` conjunction over every blocked address. The tests check that
the rule file and the JSON policy decide the three example cases identically.

### Groups: an existential over a derived relation

```prolog
member("club", "pat@x").  member("club", "sam@x").  member("family", "jo@x").
group(G) :- member(G, _).

permit one_group :- group(G), proves(pol.only({A | member(G, A)})).
```

`one_group` compiles to one permit per group: a program may email any members
of one group, but not mix groups. Derivations may be recursive
(`reach(X, Z) :- knows(X, Y), reach(Y, Z).`).

## Where should a lookup live?

"Only email my contacts" can be written in two places, and they mean
different things.

**(a) In the program and its guarantees.** A trusted lookup function, say
`contacts() -> list[str]`, reads the address book when the program runs. The
program emails only addresses it got from `contacts()` and states that as a
guarantee, written here `only(contacts())`. (A guarantee's arguments must be
literals, so in practice it is a contract helper stating provenance, in the
style of `addresses_from(UserRow, "email")` in `examples/email-from-db`.) The
guarantee is *symbolic*: "every recipient is whatever `contacts()` returned",
and it holds against the address book as it is at run time.

**(b) In the approval rules, as loaded facts.** The policy loads
`facts colleague(str) from "colleagues.csv" with header.` and permits
`proves(pol.only({A | colleague(A)}))`. The set term is grounded when the
policy loads, so the rule asks the prover for `only(['ann@…', 'bob@…'])`, a
*literal* list: a snapshot of the file at approval time.

**They do not combine automatically.** Permit needs the program to entail the
rule's ground clause. If the program proves `only(contacts())`, the prover
knows only that each recipient is some value `contacts()` returned; nothing
says those values lie in `['ann@…', 'bob@…']`. The clause is not entailed,
the permit rule does not fire, and the request falls to **Ask**. That is
safe, because a human decides, but a user who has the same people in both
places will expect a Permit and be surprised.

**Recommendation: one source of truth.** Keep the list in one data file and
point both at it: the trusted `contacts()` reads `colleagues.csv` at run
time, and the rule file loads the same `colleagues.csv` as facts. Then the
two at least agree on the data, and the file is protected once, as policy
authority. Until they are linked (below), write the
program's guarantee against the literal list the policy grounds
(`only(["ann@…", "bob@…"])`), or let the program fall to Ask.

**Future work: a sound link.** The link would be a trusted lookup whose
postcondition is stated against the loaded relation, for example a scalar
check

```python
@clauz3.ensures(lambda addr, result: not result or addr in COLLEAGUES)
@clauz3.trusted
def is_colleague(addr: str) -> bool: ...
```

where `COLLEAGUES` is the list the policy grounded `colleague` to. A program
that emails only addresses for which `is_colleague` returned true would then
prove `only(COLLEAGUES)` and match the permit rule. It is sound only if three
snapshots agree: the list the postcondition names at prove time, the list the
policy grounded, and the data `is_colleague` consults at run time. That needs
the trusted function to pin the content hash recorded in `fact_files` and to
refuse (raise, so nothing is sent) when the file it reads at run time has a
different hash, plus a way for the trusted layer to name a policy relation.
A list-returning `contacts()` additionally needs postconditions that
quantify over a returned list, which the prover does not support yet
([quantified postconditions](../todos/quantified-postconditions.md)). Neither
piece is small, so the link is not built.

## Limits

- **No negation over user relations, no comparisons.** A body cannot say
  `not contact(A)` or `P > 10`. Both are easy to add safely (stratified
  negation over the user model; comparison builtins over bound variables) and
  were left out to keep the core minimal.
- **Quantifying over trace events needs a contract.** "Every email goes to a
  contact" requires a set-valued contract such as `only_emails`; with only a
  single-address contract the rule can express the stronger, existential
  reading.
- **Grounding can grow.** A permit body with several unconstrained
  variables multiplies prover calls. Each call is a full re-proof of the
  program.
- **Per-request only.** As with JSON policies, there is no ledger across
  requests, so "at most ten bookings a month" is out of scope.
- **The rule file and its fact files are policy authority.** Their facts
  decide what is accepted, so they need the same operator ownership,
  integrity and placement outside the agent's writable scope as the JSON
  policy. `clauz3 start` protects every fact file the policy loads.
- **The vocabulary is not typed.** The checker does not know a contract's
  parameter types; a wrong argument is found when the clause is proved, and
  that rule is undetermined (for a deny, the request goes to Ask).

## Future work

- **Agent-assisted authoring.** An agent proposes rules from a user's
  description; the static checker, `policy-compile`, and replay against history
  are the review surface.
- **Induction from approval history.** Remembered decisions
  ([persistent profiles](../todos/persistent-approval-profiles.md)) are
  labelled examples; learning rules from them is an inductive logic
  programming problem over this language.
- **Rule analysis.** Redundancy, conflict and permission-expansion checks
  between rule revisions, using subsumption between rule bodies.
- **Event classes in rules.** A grant's `within` names event classes
  directly; a clause still has to be a named contract, so
  `proves(fs.Write.empty())` is not yet possible.
- **Strict grants.** An operator flag that refuses permit rules without
  `within` instead of warning about them.

## Prototype

| Piece | Where |
| --- | --- |
| Parser, static checks, user model, compiler | `src/clauz3/approvals/rules.py` |
| Fact files, `fact_files` audit | `read_fact_file` in `rules.py` |
| Refuse after a policy or fact file changes | `check_policy_unchanged` in `policy.py`, called by the approval service |
| Fact files as protected paths and in the resume fingerprint | `start_session` in `sessions/launcher.py`, `selection_fingerprints` in `sessions/records.py` |
| `.rules` dispatch in `load_approval_policy` | `src/clauz3/approvals/policy.py` |
| Undetermined deny falls to Ask | `_evaluate_rules` in `policy.py` |
| Grants: `within` syntax and compiled form | `_Parser._kinds`, `compile_program` in `rules.py` |
| Grants: the empty-complement obligation | `Complement`/`outside` in `events.py`; `prove_text(grant=...)` in `prover.py`; `_entails_all` in `policy.py` |
| Grants: refusing `effect(f)` clauses under an event class | `Complement.check_constraint` in `events.py`; `prove_text(grant_clauses=...)` in `prover.py` |
| Warning for permits without `within` | `ApprovalPolicy.warnings` in `policy.py`; `policy-compile` |
| `clauz3 policy-compile FILE.rules` | `src/clauz3/cli.py` |
| Examples | `examples/tennis/approval.rules`, `examples/email/approval.rules` |
| Tests | `tests/test_approval_rules.py`, `tests/test_approval_fact_files.py`, `tests/test_grant_reuse.py` |
