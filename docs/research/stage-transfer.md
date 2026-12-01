# What a result from one compilation stage proves about the next

A bound on a relaxed model can rule out work in a more detailed compiler stage. A solution in the relaxed model supplies a candidate to lower. It becomes an upper bound for the detailed stage when the compiler establishes that a corresponding detailed solution is feasible and meets the claimed cost.

## The stage-transfer theorem

Let A be the feasible alternatives of an abstract stage and C the feasible alternatives of a concrete stage for one declared contract. A member may be a complete solution, including the choices and execution evidence needed by the contract. Write `aCost(a)` and `cCost(c)` in a common ordered objective. The proof needs only transitivity; no finite domain, optimal-solution existence or numeric capacity is assumed.

For a query such as “uses this representation,” let `Q_A` and `Q_C` be the corresponding predicates. Supply a relation `R(c,a)` and establish **coverage**:

> For every feasible c there exists a feasible a such that R(c,a), aCost(a) ≤ cCost(c), and Q_C(c) implies Q_A(a).

The witness a may depend on c. Preserving inequality in this direction lets the abstract stage be more optimistic. It may also include extra solutions.

1. **Lower bounds.** Suppose every feasible a satisfying Q_A has aCost(a) ≥ L. Take any feasible c satisfying Q_C. Its coverage witness satisfies Q_A, hence L ≤ aCost(a) ≤ cCost(c). This proves the same lower bound on the concrete query.
2. **Inclusive pruning.** Suppose no feasible abstract Q_A solution costs at most H. If a concrete Q_C solution cost at most H, its witness would have aCost(a) ≤ cCost(c) ≤ H, a contradiction. Thus the detailed stage can drop this query without losing any solution through H, including ties. For a scalar total order, a lower bound prunes at inclusive H only if L > H. A lower bound equal to H permits a solution costing exactly H. A search explicitly restricted to strict improvement has a different cutoff contract.
3. **Upper bounds.** A particular abstract solution costing at most H transfers as a concrete upper bound if a feasible related c exists and cCost(c) ≤ H. This is a separate obligation. For example, if the only concrete alternative costs 2 and projects to an abstract alternative of cost 1, coverage holds. Reusing the abstract incumbent of 1 as a concrete cutoff discards the actual optimum. Likewise, an incumbent from an earlier contract requires a feasible witness under the new contract.
4. **Composition.** With one more stage B, choose the feasible B witness for c and then the feasible A witness for that b. The composed relation is “there exists a feasible b related on both edges.” The cost inequalities compose by transitivity, as do the query implications. Each edge can discharge its own obligations. A failed projection on one edge prevents claims that rely on that edge; an independently checked concrete witness still proves its own upper bound.

The executable check negates these claims in uninterpreted stage domains and an uninterpreted objective preorder. It also constructs the incumbent and tie counterexamples. Every UNSAT or SAT is checked explicitly; a timeout or unknown fails the check. The argument above remains the human-readable proof. [Machine checks](../../verification/stage_transfer.py)

## Where the compiler must establish coverage

For resource bounds, a concrete scheduled operation has an actual legal issue choice. If the abstract stage charges the minimum **over a superset of those legal issue choices**, each abstract per-operation charge is at most the charge of the actual choice. Summing with nonnegative weights preserves the inequality. A forced operation must fall in the abstract interval in every represented schedule, the capacity row must cover every eligible issue port, and its free capacity must be a valid upper bound for the same interval. Those are checkable premises of an interval-energy cut. Removing a legal concrete mode from the abstraction or charging capacity already occupied twice can invalidate an exclusion. Dropping a dependency ordinarily enlarges the abstract feasible set and weakens its lower bound. An abstract schedule then still needs a legal concrete realization to serve as an upper bound. [Stage 1 and Stage 2 count bounds](count_bounds.md)

For a **code substitution**, compare the old and new subprogram at the interface the surrounding program actually observes. For every permitted input and incoming state, the replacement must produce its declared live outputs in the required representation, maintain the observable memory frame and ordering, and obey the scratch, dependency and resource interfaces used by the surrounding schedule. Intermediate yields, timing deadlines, data-dependent control and the lifetime of borrowed memory are part of this obligation whenever the surrounding contract observes them. Equal final arithmetic alone does not imply that inserting a substitute into a fixed schedule is legal. If the compiler reschedules the surrounding program, its new validated schedule provides a new witness; the old schedule's certified makespan transfers only under an explicit compatible schedule map.

The quantifier order matters for control flow. A fixed executable that meets a cutoff on every permitted path can witness a worst-case bound. Finding a different schedule separately for each input does not establish such a fixed executable. For a contract scoring one specified input, evidence on that input has the corresponding narrower scope. Recorded cycle counts, upper bounds from validated schedules, lower bounds on relaxed makespans, and numerical issue totals therefore retain their own units and contracts across a handoff.

Reusing a certificate also requires matching the actual objective, threshold convention, model premises, graph/interface identities, and the query whose image was proved. A digest can establish identity of a checked premise. It cannot establish feasibility, coverage or resource domination. The theorem transports an already established abstract predicate and bound. The count-bounds offline verifier rebuilds the trusted resource/path/choice premises for the supplied instance and incumbent. Its generic row checker certifies a nonnegative combination, verifies exact variable cancellation, and applies integer rounding only to an integral left-hand side. Such a certificate discharges the original abstract inequality. The projection then explains why the inequality applies to the concrete schedule. [Offline count-bounds certificate](count_bounds_offline.md)

## Concrete substitution at a gathered-node boundary

For a word mask K, the code can pair lazy state s and an adjusted node n XOR K because

```text
s XOR (n XOR K) = (s XOR K) XOR n.
```

Suppose a complete band of W original tree words is encoded by XORing each word with K. Reads must select the same logical node on every path. Reapplying the encoding to the same band restores every original tree word by involution; words outside the band are unchanged both times. The machine checker proves both properties for an arbitrary 32-bit mask and state, arbitrary integer index and arbitrary initial array. Physical admissibility still requires valid, nonwrapping machine addresses; previously prepared tables that require raw nodes must capture them before mutation; raw consumers of the band cannot be scheduled inside the encoded interval; and all observable points must see their required memory frame. A table in input/output storage instead requires earlier input reads to finish and final output writes to cover its lifetime.

There is a separate, quantitative transfer for a **specific** producer. If U incoming word uses could each remove at most one explicit mask XOR, the gross credit is at most U arithmetic lanes. If this producer necessarily emits one XOR per word to prepare a fresh complete W-word table, it charges W lanes. Thus its net arithmetic saving on these operations is at most U − W, before addresses, memory traffic, scratch, or restoration. The premise describes the emitted constructor; a shared record producer that already supplies adjusted words has a different incremental cost. This argument places no bound on possible scheduling improvements.

For one 256-lane visit to the 256-word depth-8 band, these terms give at most zero net arithmetic lanes from this standalone edit. Restoring the in-place tree by a second complete XOR pass costs another 256 lanes. The materialized graded 895 comparison obtained 1,039 cycles for that restored-tree choice; its physical replay and temporal equivalence include the protected tree frame on both supported headers. A preadjusted child in another layout may transfer the arithmetic identity but needs its own address, lifetime and setup evidence. [Measured constructor and its guards](encoded-gather-boundary.md)

Reproduce the generic stage laws, countermodels and the independent word-array substitution lemmas with `uv run python -m verification.stage_transfer`.
