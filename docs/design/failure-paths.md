# Failure paths: preconditions and effects before an exception

Status: implemented, 2026-12-11. Responds to point 3 of the second manuscript
review ([clauz3-manuscript#38](https://github.com/normalform-ai/clauz3-manuscript/issues/38)).
The LaTeX for the manuscript is in
[`failure-paths-paper.tex`](failure-paths-paper.tex).

## The problem

Theorem 1 of the manuscript (conditional soundness) quantifies over runs that
complete normally. Two claims went further than it supports.

**Preconditions.** The prover discharged each trusted call's `requires`
obligation under all of the givens $G$. That included the guarded
postconditions of the same call and of every later call. When an `ensures`
holds only because the `requires` did, the argument is circular. With
`requires(lambda x: x >= 0)` and
`ensures(lambda x, result: result == x and result >= 0)`, the call `f(-1)`
"proved" its own precondition. (In that example the canary happened to report
`VACUOUS`, since the postcondition contradicts the argument. A later call
`g(n)` with `ensures(n >= 0)` after `f(n)` reported `proved!`.)

**Effects before a failure.** Corollary 2 (*Interrupted prefixes*) covers an
interrupted run only when its trace is a prefix of a normally completing one.
A run that ends in an unavoidable exception may have no such extension, and
its earlier effects have still happened. The same leak occurred here: the
guarantee was checked under all of $G$, so a later call's postcondition could
vouch for an earlier effect. In

```python
addr = lookup_address()
send_email(addr, "first")
send_verified(addr, "second")   # ensures addr == "bob@example.com", refuses otherwise
```

`only(["bob@example.com"])` was proved, although a run with another address
sends the first email and then fails.

## The change

Both fixes use one device: **every trusted call is an end point of the
path.** A call ends the path when its precondition fails (the run-time check
refuses it) or when the call itself refuses, which a trusted call may do at
run time for any reason. Neither performs the call's effect or returns a
result.

In the encoding, call $k$ with reachability condition $c_k$ gets an abort
term

$$a_k \;=\; c_k \wedge (\neg\mathit{pre}_k \vee r_k),$$

where $r_k$ is a fresh proposition (a fresh uninterpreted predicate of the
frame indices inside a symbolic loop). Everything after the call is
conditional on $\neg a_k$: the call's own fact, its guarded postcondition
$c_k \wedge \neg a_k \Rightarrow \mathit{post}_k$, and the reachability
condition of every later statement. A `raise` was already an end point of
this kind.

Obligations are then:

- **Preconditions**, unchanged in form: $G \wedge c_k \wedge \neg\mathit{pre}_k$
  must be unsatisfiable. A model of $c_k \wedge \neg\mathit{pre}_k$ makes
  $a_k$ true, which makes every later given vacuous. Calls before $k$ must
  have returned for $c_k$ to hold, so their postconditions are in force.
  The obligation is discharged under the path condition and the givens of
  strictly earlier calls, which is what the review asks for. The same holds
  for `assert` and for a helper function's `requires`, which is now evaluated
  once, on entry, against the arguments as passed (a body that rebinds a
  parameter no longer changes what the precondition reads).
- **Raises**, unchanged: a reachable `raise` fails the proof, unless the
  target declares it with `@deal.raises` (possible through `prove_text`, not
  for agent code, which `validate_untrusted_source` refuses). A declared raise
  is a way the program really ends, so every guarantee, safety contract or not,
  is checked on its path, as before this change.
- **Refusals** are not obligations. $r_k$ is free.
- **Guarantees.** Write $\mathit{done}$ for "no trusted call stopped the
  run", the negation of the disjunction of the abort terms $a_k$. Raise
  conditions are not in it (see above). For a
  contract $C$ with safety part $C_\mathrm{pc}$ (below), the obligation
  is that
  $$G \wedge \neg\bigl(\llbracket C_\mathrm{pc}\rrbracket \wedge (\mathit{done} \Rightarrow \llbracket C\rrbracket)\bigr)$$
  is unsatisfiable. When $C$ is a safety contract this is just
  $G \wedge \neg\llbracket C\rrbracket$, now over all paths, including those
  that stop early with the effects so far.

`AgentTheorem.evaluate_guarantee` finds $C$ by capturing the one contract the
guarantee solves; the guarantee grammar makes it exactly one. Only a theorem
driven directly, below the grammar gate, can solve none or several. Then the
whole guarantee must hold on every path, the strongest reading and the one
`main` used, rather than the weaker completion-only one.

### Which contracts are checked on failure paths

A contract is checked on every path when it is a *safety* contract: one that
says "nothing bad has happened yet" of the effects so far, and so can be
asked of a run at any point. `ContractSpec.prefix_closed_part()` says which
part of a contract is (the name is historical: all of them except the sum
bound are also prefix-closed, meaning that deleting a suffix of a trace that
satisfies them cannot falsify them):

| contract | on failure paths |
|---|---|
| `all(p)`, `empty()`, `distinct(k)` (with or without `where`) | checked |
| `count() <= n`, `count() < n` | checked |
| `sum(s) <= n`, `sum(s) < n` | checked, against the effects performed so far, whatever their signs |
| a conjunction | its checked conjuncts are checked |
| `count() >= n`, `sum(s) >= n`, `shares_value`, fluents, anything else | normal completion only |

A lower bound is the clearest non-example: `count() >= 1` cannot hold of a
run that stops before its first email. Those contracts keep the
normal-completion reading of Theorem 1.

A sum bound is a running-total bound. With refunds it is not prefix-closed:
`charge(-10); charge(100); charge(-60)` ends at 30 but passes through 90.
Every trusted call may refuse, the refund included, so a run can stop at 90,
and the money is spent. The bound is therefore required at every end point
of the path, of the effects performed by then, whatever their signs. An
earlier version exempted any path with a negative contribution so far, and
proved that program against `spend_at_most(50)`
(`test_a_spend_with_a_refund_after_a_failure_is_checked`). A program whose
total dips above the bound before a refund now fails, even when every run
that completes would satisfy it.

### Loops

Inside a symbolic loop the body runs once for a symbolic index $i$, so
$r_k$ is $R_k(i)$, a different proposition per iteration. A loop that can
`break` already has a stop Skolem, the first iteration that breaks. That
index now also counts the first iteration that ends the path early, so the
iterations after it are out of bounds, exactly as after a `break`. Without
that, a refusal before the `break` let the model run on and book a second
court in `examples/tennis/cases/weekly_booking_pass.py`. A fact whose
condition implies "this iteration ends the loop" is counted once at the stop
index, as before.

A loop without `break` has no stop index. On a path where iteration $m$
refuses, the solver may then let the other iterations refuse or not, so the
effects it counts are every iteration's effects up to its own end point. That
may include more effects than a real prefix. A model in which the iterations
after $m$ refuse at their first trusted call is the real prefix, and the
obligation must hold in every model, so the extra models cost only
completeness, for sums with contributions of either sign as well.
`raise` inside a symbolic loop is still an obligation; a failed precondition
is the quantified body obligation; a refusal is lifted as
$\exists i.\ \mathit{bounds}(i) \wedge a_k(i)$ and ends the path after the
loop.

### The canary

Refusals make $G$ satisfiable by construction: refuse the first call and
nothing is assumed. The vacuity check therefore asks whether $G$ is
satisfiable with every refusal flag fixed to false, which means some run gets
every call to return. Substituting `false` for the flags (rather than
conjoining their negation) keeps the check free of a new quantifier. Each
refusal records its flag's declaration, so the substitution names exactly
those symbols; a program variable cannot be mistaken for one. A call whose postcondition no result can
satisfy is still reported `VACUOUS` (`test_an_unsatisfiable_postcondition_is_still_vacuous`).
Differential testing samples inputs from the same no-refusal models, because a
concrete replay runs every trusted call to completion.

## Statements

The assumptions are (A1)–(A4) of the manuscript. (A1) is read as before for a
call that returns. A call that refuses performs no effect: the boundary is not
partially applied, the same proviso as Corollary 2.

**Proposition (Preconditions hold when reached).** Assume (A1)–(A4), that the
target is accepted, and that every precondition obligation is `OK`. In every
execution from bundle $B$ that satisfies the target's preconditions, whether
it completes or not, each reached trusted call is reached with arguments its
`requires` permits.

*Proof sketch.* Suppose some run reaches a call $k$ (in iteration context
$\vec\imath$) whose precondition fails, and take the first such occurrence. Build
a valuation from the run: inputs $\sigma$; the results of the calls that
returned before $k$, with $r_j$ false for each of them; anything for $r_k$; and
for every frame index the run never reached, $r$ true at the first trusted call
of that iteration. Each guarded postcondition is true: by (A1) for a call that
returned, and vacuously for any other, since its guard contains some
$\neg a_j$ that is false. The stop-index givens hold of the run's stop
indices, and the background axioms hold of any valuation. So the valuation
models $G$, and by (A3) it makes $c_k \wedge \neg\mathit{pre}_k$ true. That
contradicts the `unsat` verdict, which (A4) makes reliable. The argument never
uses a postcondition of $k$ or of a later call.

**Corollary (Effects before a failure).** Let $C$ be a safety value-level
contract (`all(p)`, `empty()`, `distinct(k)`, `count() <= n`, or
`sum(s) <= n`, with contributions of either sign) whose obligation is `OK`. Assume (A1)–(A4) and that a refusing call performs no
effect. Then every execution that satisfies the target's preconditions and
either completes normally or stops at a `raise`, a failed `requires`, or a
refusing trusted call has a trace satisfying $C$. No normally completing
extension is required.

*Proof sketch.* Build the valuation as above, now from the whole run: calls
that returned have $r$ false and satisfy their postconditions by (A1); the
refusing call, if any, has $r$ true; unreached iterations refuse at their
first call. This models $G$. A fact's condition is true in it exactly when the
call returned in the run, since every later fact is guarded by the abort that
ended it. So Lemma 1 (representation) holds of the interrupted trace, with
(A3) extended to executions that stop at an end point. The obligation is
`unsat`, so the valuation satisfies $\llbracket C_\mathrm{pc}\rrbracket =
\llbracket C\rrbracket$. Lemma 2 (contract-compiler soundness) gives
$E_\sigma(F) \models C$, and $E_\sigma(F)$ is the run's trace. $\square$

The argument never uses prefix-closedness: it checks the stopped run's own
trace, because that trace is the fact set of a model of $G$. Prefix-closedness
only explains which contracts can sensibly be asked of every path. A lower
bound cannot, since a run that stops early falsifies it however good the
program.

The other contracts keep their previous reading exactly: the
obligation conjoins $\mathit{done} \Rightarrow \llbracket C\rrbracket$, a
completing run makes $\mathit{done}$ true, and so does a run ending at a
declared `raise`.

## Behaviour change

Every bundled example and library case keeps its pinned conclusion (the
exact-conclusion tables in `tests/`). New proofs that now fail are those that
relied on a later call to justify an earlier precondition, assertion or
effect. `tests/test_failure_paths.py` has one case of each, with controls
that put the same calls in the safe order. It also pins what did not change:
a declared `raise` path is checked for a lower bound and for a final-state
fluent (the door left unlocked), as on `main`. Undeclared raises fail as
obligations; a declared one with an `only` violation before it fails on the
guarantee, on `main` and here.

## What the Lean development would need

`normalform-ai/clauz3-lean` mechanises Theorem 1 for a core fragment. It has
no preconditions and no exceptional outcome: `Exec` (Syntax.lean) only derives
runs ending in `.norm` or `.brk`, and `Iface` has only `post` and `qpost`.
Mechanising the statements above would need:

1. **Syntax and semantics.** An outcome `.abort` and `Exec` rules for it: a
   `call` that refuses (no result, empty trace, `.abort`), a failed
   precondition (`Iface.pre : Name → V → Prop`), a `raise` statement, and
   propagation through `seq`, `ite` and both loop forms (a loop stops at the
   aborting iteration with the trace so far). The oracle needs a refusal
   component, e.g. `Oracle.refuses : Label → List Nat → Bool`.
2. **Symbolic execution.** `sx` threads an abort term: each call adds
   $c \wedge (\neg\mathit{pre} \vee r_\ell(\vec\imath))$, and the `SIn.act`
   predicate conjoins its negation. `Asg` gains the refusal predicates.
   Facts and guarded postconditions take the new reachability. The
   precondition obligations become a second output of `sx`.
3. **Encoding.** `Proves` checks $G \wedge \neg(\llbracket C_\mathrm{pc}\rrbracket
   \wedge (\mathit{done} \Rightarrow \llbracket C\rrbracket))$, with
   `Contract.prefixPart` defined on the contract syntax, plus the
   precondition obligations.
4. **Proofs.** `run_models_givens` generalised to aborting runs (the valuation
   construction above, including refusing unreached iterations at their first
   call; `StopIndex.lean`'s stop Skolem becomes the first iteration that
   breaks *or* aborts); the representation lemma for `.abort`
   runs; a lemma that `enc` of the prefix part is `enc` of the contract for
   safety contracts `C`; then `soundness_prefix` and `pre_reached` as above. The
   existing `soundness` follows from the new obligation by specialising to
   `.norm` runs, so it should survive with a changed `Proves`.
