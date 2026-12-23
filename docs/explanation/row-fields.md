# Row fields, row returns and sealed rows

A note for the manuscript's Language and Prover sections, and for the Lean
model (`normalform-ai/clauz3-lean`). The user-facing reference is
[Effect specs: Row fields](../reference/effect-specs.md#row-fields).

## What changed in the language

1. **Field projection in relation predicates.** A fact field may hold a
   `clauz3.Row`. A predicate, key or selector may read that row's fields:
   `Egress.all(lambda e: e.value.kind == "released")`,
   `Book.all(lambda b: b.r.name in names)`. It works in `all`, `where`,
   `empty`, `count`, `sum`, `distinct` and `shares_value`. Row fields are
   `str`, `int` or `bool`, so projection is one level below the fact field.
2. **Bare row returns.** A trusted function may be annotated `-> SomeRow`. It
   no longer has to return a one-element `list[SomeRow]`.
3. **Sealed rows.** `class Data(clauz3.Row, sealed=True)` declares a
   schema only trusted code may construct. The prover and the interpreter
   both refuse `Data(...)` in an agent-authored program, and refuse a
   program-declared schema with class keywords.
4. **Row parameters are checked at the trusted boundary.** A trusted
   parameter annotated with a Row schema accepts only a row of exactly that
   schema, in both engines. Without this, a program could declare an
   unsealed look-alike with the same fields, build `Laundered(kind=
   "released", ...)` and pass it where a sealed row is expected.

## Encoding

Rows were already encoded as Z3 algebraic datatypes, one per schema: a
single constructor `mk_S(f₁, …, fₙ)` and one selector per field. A
`list[S]` result is an array `Int → S` with a symbolic length. Nothing about
that changes.

- **Projection** compiles `e.value.f` to `f(⟦e.value⟧)`, the selector applied
  to the argument's term. This is the term the program's own `value.f` and
  the producer's `ensures` already denote, so the guarantee, the path
  condition and the postconditions share one vocabulary and no new axioms
  are needed. The selector is chosen by the schema of the value's sort, not
  by the parameter's annotation. A field that schema lacks is refused
  (`UnsupportedError`), so projection is total on every term it is applied
  to.
- **Bare row returns** materialize a fresh constant of sort `S`, or, inside a
  symbolic loop, an uninterpreted function `S(i₁, …, iₖ)` of the enclosing
  iteration indices. This is the same treatment as scalar results (one value
  per iteration, never one value reused across iterations). The function's
  `ensures` constrain the result through the existing guarded-postcondition
  path, and the Unicode domain is added for every `str` field, as for one
  element of a `list[S]`.
- **Row domains share one quantifier.** A row's Unicode domain used to be
  one `∀` per `str` field; it is now a single `∀ i` whose body bounds every
  field at `i` (each conjunct guarded by its own field's length). This is
  equivalent, applies to query rows too, and makes refutations over rows
  with several text fields cheaper.
- **Unicode domains are checked lazily.** Z3 5.x is slow to satisfy the
  domain quantifier once an `ensures` fixes a row field to a literal (`kind
  == "released"`). That doubled the data-use library's proof time, from 28 s
  to 55 s of CPU for its 21 cases; Z3 4.16, which clauz3 locks, shows only
  32 s. The prover now solves each obligation without the generated domains
  of fresh strings, rows and query results. An `unsat` answer holds a
  fortiori. A `sat` model counts only once decoding shows every bounded
  string is valid Unicode; otherwise the complete check runs. This is an
  implementation strategy, not an encoding change: the formula decided is
  the same, so the Lean model needs no new obligation.
- **Sealing and the boundary check** add no solver terms. They are
  admission rules: the symbolic executor refuses the constructor call
  `S(...)` for a sealed `S`, and a trusted call whose Row-annotated
  argument is not a `RowSort` of exactly that schema; the interpreter
  refuses both at run time (`type(arg) is S`). Trusted bodies are never
  symbolically executed, and at run time they are ordinary Python, so they
  may construct sealed rows.

## What it buys

With sealing and the boundary check, a field fixed by a trusted `ensures`
is a statement about provenance. In `examples/datagate/`, `read_dataset`
and `release` both return the sealed schema `Data`; `release` ensures
`result.kind == "released"` and `read_dataset` ensures `result.kind ==
"sensitive"`. `Egress.all(lambda e: e.value.kind == "released")` then
means: every egressed value is a result of `release`. A program that sends
the handle fails with a counterexample (its `kind` is `"sensitive"`), and a
program that builds its own `Data`, or a look-alike schema, is refused
before solving. A library with separate schemas for handles and released
values (as `clauz3-tools-datause` has) gets a refusal rather than a
counterexample when the wrong schema is passed.

The guarantee is only as strong as the trusted layer: every trusted function
returning a sealed schema must have an `ensures` that pins the
distinguishing field, and the trusted layer must not expose a function that
copies an arbitrary value into one. This is the same trust as any other
postcondition (assumption A1).

## Soundness argument, informally

Value-level contracts are already sound for any value type `V` and any
predicate that is a function of the concrete fact (Theorem `thm:sound`;
`Contract.lean`'s predicates are functions of the occurrence). Projection
is such a function, and its Z3 encoding agrees with Python's attribute read
on every row the program can hold, because:

1. every row value is a constructor application or a trusted result, and in
   both cases its sort is its schema's datatype;
2. the selector is applied only to terms of its own sort (the schema is read
   off the term, and a missing field is refused);
3. on a constructor application, the selector returns the argument Python
   stored, and on a fresh trusted result, the solver ranges over every
   value Python's domain allows, narrowed only by `ensures` (A1).

Sealing is not needed for soundness of the proved formula. It is needed for
the formula to mean what an approver reads ("only released data leaves"),
and is a refusal, so it can only remove programs from the admitted set.

## Obligations for the Lean model

The Lean model does not need new contract forms. It needs:

1. **Record values in `V`.** An instance of `V` with records (finite maps
   from field names to scalars, or a sum of per-schema products) and a
   projection `proj : Field → V → Option V`. The model then shows that a
   contract whose predicate uses `proj` is a value-level contract, which is
   immediate if predicates stay arbitrary functions of the occurrence.
2. **Encoding agreement for projection.** If `enc` is extended with a
   symbolic projection, a lemma that it commutes with evaluation:
   `eval (sproj f t) a = proj f (eval t a)` whenever the schema of `t`
   declares `f`. Refused projections are admission failures (`sx = none`).
3. **Row-typed trusted results.** `Stmt.call` already gives a fresh result
   constrained by guarded `ensures`, indexed by iteration through
   `Asg.res ℓ ctx`. A row result is the same with `V` a record, so no new
   case is expected; it is worth stating that results are per iteration,
   matching the prover's `S(i₁, …, iₖ)`.
4. **Sealing as provenance.** New admission side conditions: no
   constructor application of a sealed schema in the program, and every
   argument to a Row-annotated trusted parameter has exactly that schema. The lemma to
   prove is that in every admitted run, every sealed value in the
   environment or the trace is (a copy of) some oracle result `ρ ℓ ctx` of a
   trusted call whose return schema is that sealed schema. Combined with the
   postcondition step of `Exec`, this gives: every sealed value satisfies
   its producer's `ensures`. That is the lemma the data-use egress guarantee
   rests on.

## Known limits

- Rows still cannot nest (a field cannot be a row) or be stored in program
  containers, so projection is one level deep.
- Inside a loop over a trusted `list[str]`, an `ensures` that equates a
  result's string field with the loop element (`result.dataset == dataset`)
  can make refutation come back `unknown` from Z3 (a skipped or partial
  proof, not a pass). The same holds on `main` for a scalar `-> str` result
  with `ensures(lambda name, result: result == name)`. The same loop over a
  `list[Row]` query produces a counterexample, which is why
  `examples/datagate/` iterates over `list[Dataset]`.
