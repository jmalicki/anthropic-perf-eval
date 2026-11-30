# Can a compact Stage 1 hand Stage 2 a Pareto frontier?

Research note, November 2026. Speculative. No code, defaults, schemas or solver runs change.

The plan of record splits one optimization into two bounded models. It is described in the
"902-frontier" study README, section "One optimization with two bounded CP-SAT models"; that study
is on a local-only commit, `2a38b49`, and is not on GitHub. Terminology for witnesses, certificates
and scope follows the uncertainty note, PR #134 (branch `research/macro-micro-uncertainty`, file
`docs/research/macro_micro_uncertainty.md`); "uncertainty note" below means that PR. This note asks a narrower question. Can
Stage 1 compute, per site or per region, the set of *trade-offs* between demand coordinates, and
leave the choice among them to Stage 2?

Companion note: [pareto_bound_sets.md](pareto_bound_sets.md) gives the two-sided bound contract
`L(B) <= opt(B) <= U(B)` per family and its published sources. Its use here is the subsection
"Two-sided bounds" below.

Every claim carries one label:

- **THEOREM**: holds in general. A proof sketch follows it.
- **SCOPED GUARANTEE**: holds within a stated scope (a model, an objective, a context class).
- **CONJECTURE**: not proved. Section 8 says what would settle it.
- **OBSERVATION**: measured. The source is given. Not a claim about other instances.

One objective stays primary throughout: **simulator cycles** of the whole stitched kernel. Every
coordinate below is a proxy for it. No front, floor or score replaces it.

## Exact all-optima criterion (stated first, separately from the hypothesis)

This criterion is exact. The hypothesis in section 1 is not: it is about ranking and approximation.
Section 11.1 separates three kinds of exclusion. This criterion is what mechanisms (b) (certified
exclusion, including the two-sided bounds below) and (c) (proved symmetry) satisfy, and what
mechanism (a) (dominance alone) does not guarantee. Section 11.5 gives two measured examples on 4-site
slices. Certified bounds cut Stage 2 from 81 encoding plans to 27 in one, by pinning a site, and to 6
in the other, by proving counts only. Both keep every optimal encoding plan.

**Setting.**

- `S` is the set of full schedules: every Stage 1 and Stage 2 decision, down to issue cycles.
- `c(s)` is the simulator cycle count of schedule `s`. `OPT` is the minimum of `c` over `S`.
- `pi(s)` is the Stage 1 projection of `s`: the choices Stage 1 makes (site encodings, a front entry
  per site).
- `R` is the set of projections Stage 1 retains. Stage 2 searches `pi^{-1}(R)`, the schedules whose
  projection is retained.
- `U` is a validated upper bound: `U = c(s0)` for a schedule `s0` that has been simulated and checked.

**Query.** `Q_le(R, U)`: does there exist `s` in `S` with `pi(s)` not in `R` and `c(s) <= U`?
`Q_lt(R, U)` is the same query with `c(s) < U`.

**THEOREM (all optima).**

1. If `Q_le(R, U)` is UNSAT, every optimal schedule has its projection in `R`. Stage 2 restricted to
   `R` can then reach every optimal schedule.
2. Conversely, if `U = OPT` and every optimal schedule has its projection in `R`, then `Q_le` is
   UNSAT. So when `U = OPT`, the condition is exact: UNSAT if and only if all optima are retained.
3. If `U > OPT`, UNSAT is still sufficient but no longer necessary. An `R` that retains every
   *optimum* can still give SAT, through an excluded suboptimal schedule with `OPT < c <= U`. (An
   `R` that retains every *projection* excludes nothing, so its query is always UNSAT.)

*Sketch.*

1. An optimal `s` has `c(s) = OPT <= U`. If `pi(s)` were not in `R`, `s` would satisfy the query.
2. When `U = OPT`, any `s` that satisfies the query is optimal, so it would be an optimum outside `R`.
3. The test below gives a counterexample with `U = 3`.

**THEOREM (strict query preserves the value, not the ties).** If `Q_lt(R, U)` is UNSAT, then every
schedule with `c < U` has its projection in `R`.

- If `OPT < U`, every optimum is retained.
- If `OPT = U`, optima outside `R` can exist, so tied optimal schedules can be lost. The optimal
  *value* is still held, but by the incumbent `s0`, which need not lie in `pi^{-1}(R)`.
- So the value is preserved by "Stage 2 over `R`, plus the incumbent", not by the restriction alone.

*Sketch.* Same argument with `<`.

**Two-sided bounds (mechanism (b); [pareto_bound_sets.md](pareto_bound_sets.md)).** For each
family or branch `B` of Stage 1 choices, Stage 1 may certify `L(B) <= opt(B) <= U(B)`, where
`opt(B)` is the best simulator cycle count over all legal completions of `B`.

- `L(B)` comes from a proved relaxation: every completion of `B` satisfies it.
- `U(B)` comes from a validated feasible completion inside `B`, or from a proof that a construction
  always yields one within the bound. A global incumbent bounds only the families that contain it.
- Both are scoped to the stated instance, interface, context and pins. An endpoint proved under pins
  holds only while the pins hold. An unproved endpoint stays open.

**THEOREM (exclusion by two-sided bounds).** If `U(A) < L(B)` for some family `A`, then excluding
`B` keeps every optimal schedule. If `U(A) = L(B)`, `B` must be kept to keep tied optima.

*Sketch.* Every completion of `B` has at least `L(B) > U(A)` cycles, and `A` holds a completion of at
most `U(A)` cycles. So `OPT <= U(A)`, and no schedule of `B` has `c <= U(A)`. With `U = U(A)`, `B`
contributes nothing to `Q_le(R, U)`. This is the first part of the all-optima theorem, applied one
family at a time. With equality, a completion of `B` can attain `U(A) = OPT` and be a tied optimum.

Excluding at `U(A) <= L(B)` is the strict query's case: it keeps the value, not the ties. This is
the `floor > U` form of section 6.2's rule 3 and R3's `LB_family > U` (section 11).

**Pareto bound sets.** With several resource coordinates the endpoints become sets.

- **Upper-bound vectors must be jointly feasible.** Each must be attained by one witness completion,
  not assembled coordinate by coordinate. Two schedules at (arithmetic, FLOW) `(8,5)` and `(12,2)` do
  not certify `(8,2)`. This is section 4's unattainable ideal point.
- **Lower-bound sets come from relaxations.** Every feasible completion's vector lies componentwise
  above at least one member.
- **Resource bounds exclude nothing about cycles on their own.** Section 2's point is that a resource
  vector is not cycles. A resource lower-bound set excludes a family only after it is turned into a
  certified cycle floor `L(B)` and compared with a feasible cycle ceiling, as above.

**Count intervals for Stage 2 (the quota use case; mechanism (b)).** Bounding a family's *best*
cost differs from bounding a *free* Stage 2 variable over every competitive completion. Take a
count `k`, for example the number of sites of one cohort on encoding `b`. Let `S_U` be the set of
schedules with `c <= U`, for a validated `U`.

**THEOREM (count interval).** Let `M` be a relaxation with its own cost `cost_M`. Suppose that
`cost_M` is a lower bound on `c`, and that `M ∩ {cost_M <= U}` contains the projection of every
schedule in `S_U`. Suppose it is proved that `min k >= k_lo` and `max k <= k_hi` over
`M ∩ {cost_M <= U}`. Then adding `k_lo <= k <= k_hi` to Stage 2 removes no schedule of cost `<= U`,
ties included.

*Proof.* A schedule `s` in `S_U` has `cost_M(pi(s)) <= c(s) <= U`. Its projection therefore lies in
`M ∩ {cost_M <= U}` and satisfies both proved endpoints. ∎

Example: if `6 <= k <= 10` is proved this way, both rows can be passed to Stage 2.

- **Caution (witnesses are inner examples).** Two witness schedules with `k = 6` and `k = 10` are
  *inner* examples. They are not safe outer limits: a schedule in `S_U` may have `k = 5` or `k = 11`.
- One feasible schedule certifies an upper bound on the minimum *cost*. It is not a bound on `k` for
  every competitive schedule.
- **SCOPED GUARANTEE.** Endpoints proved under pins hold only while those pins hold (uncertainty
  note, D6; [pareto_bound_sets.md](pareto_bound_sets.md)).
- The per-cohort intervals are true together but do not express their coupling (uncertainty note,
  counterexample A).

**Precedent: optimization-based bound tightening (OBBT).** OBBT minimises and maximises each
variable over a relaxation with an objective cutoff `<= U`. That is the count-interval procedure
above, with `k` as the variable. Attribution below was verified against the papers' text by the
coordinator:

- The SCIP 8 MINLP paper, §2.7, Eq. (10), minimises and maximises `x_k` subject to the relaxation and
  `c^T x <= U`. The next paragraph derives valid variable bounds from it:
  <https://optimization-online.org/wp-content/uploads/2022/12/scip8_minlp.pdf#page=17>
- Gleixner, Berthold, Müller and Weltge, "Three Enhancements for Optimization-Based Bound
  Tightening", describe minimising and maximising each variable over a relaxation:
  <https://optimization-online.org/2016/03/5356/>

**Many-to-one projections.** `pi` may map many schedules to one projection (here: every ordering of
issue cycles maps to one choice string). The criterion is then over projections. "Every optimal
schedule" means every optimal schedule **up to regeneration**: Stage 2 must be able to regenerate
every schedule in `pi^{-1}(p)` for each retained `p`.

- **SCOPED GUARANTEE.** The guarantee is only as strong as that regeneration.
- If Stage 2 adds pins, windows or caps of its own, it searches a subset of `pi^{-1}(R)`. The
  criterion then says nothing about what those pins remove (uncertainty note, D6).

**Statuses.** SAT returns a schedule outside `R` that can be checked. UNSAT is a proof relative to
the encoded `S`, `c` and `pi`. UNKNOWN proves nothing (uncertainty note, D5). Every guarantee above
is conditional on `S` being modelled exactly, which is why the test uses a small instance.

**Exact test** (Part 3 of `docs/research/stage1_pareto_z3_demo.py`, z3 4.15.8; full output in
section 10).

- The instance is witness (a), section 5.1: three sites, each `P` (one `F` op) or `Q` (two chained
  `V` ops), with one `V` and one `F` slot per cycle.
- A full schedule is the site choices plus issue cycles. `pi` is the choice string.
- `U = 2` comes from a model schedule. Makespan `<= 1` is UNSAT, so `U = OPT`.
- Z3 enumerates all 6 optimal schedules: 2 each for projections `PPQ`, `PQP` and `QPP`.

```text
Part 3: all-optima criterion on witness (a); projection = site choices (e.g. 'PPQ')
    validated upper bound U = 2 from plan QPP
    any schedule with makespan <= 1: unsat (so U = OPT = 2)
    all optimal schedules: 6, projections: {'PPQ': 2, 'PQP': 2, 'QPP': 2}
    retained {PPQ,PQP,QPP}     cycles <= U: unsat -
    retained {PPQ,PQP,QPP}     cycles <  U: unsat -
    retained {PPQ}             cycles <= U: sat   PQP makespan 2
    retained {PPQ}             cycles <  U: unsat -
    retained {PPP}             cycles <= U: sat   QPP makespan 2
    retained {PPP}             cycles <  U: unsat -
    loose bound U = 3, retained {PPQ,PQP,QPP} cycles <= U: sat PPP makespan 3
```

Reading the output:

- **Set `{PPQ, PQP, QPP}`, which retains every optimum but not every projection.** `<= U` is
  UNSAT, so every optimum is retained.
- **Too-small set `{PPQ}`.**
  - `<= U` is SAT and returns the lost tied optimum `PQP` (makespan 2).
  - `< U` is UNSAT. The strict query does not notice the loss.
- **Set `{PPP}`, which contains no optimum.** `< U` is still UNSAT. The value 2 survives only
  through the incumbent, since Stage 2 over `{PPP}` alone gives 3 (section 5.1).
- **Loose bound `U = 3`.** `<= U` is SAT through the excluded suboptimal `PPP` (makespan 3), even
  though `R` retains every optimum.
  This is part 3 of the theorem.

## 0. Motivation

**OBSERVATION** (simulated). All cycle figures in this note are benchmark simulator cycles, including
the kernel's two standalone pause bundles. The 897 kernel is in this repository as a replayable witness:
[897-witness/README.md](897-witness/README.md). It contains the saved instructions, the 81 measured
assignments, and the replay command. It passes `check_upstream.sh --strict` at 897 on the frozen
layout and replays at 897 on the local layout. The 898 row is P1, a separate measured realization
from a local-only experiment branch; it is not in the repository.

| Kernel (simulator cycles) | Peak scratch (words of 1,536) | FLOW ops | Arithmetic (vector-op equivalents) |
|---|---:|---:|---:|
| 898 | 1,477 | 840 | 6,660.75 |
| 897 | 1,533 | 848 | 6,658.75 |

- The 897 kernel has 2 fewer arithmetic equivalents, 8 more FLOW ops and 56 more scratch words.
- Neither dominates the other on these three coordinates. The faster one sits 3 words below the
  scratch budget.
- The 897 was found by enumeration, not by a model. Its choices are known: address form `a` at
  round-3 packet groups 0 and 1, and `b` at groups 2 to 31 (`aabb` plus 28 `b`). It is built on the
  902 emission plan on `main`. `main`'s production builder rebuilds that plan to 902 and does not
  regenerate the 897.
- The componentwise best, (6,658.75 arithmetic, 840 FLOW, 1,477 words), was observed in neither.
  Whether any program attains it is unknown.

This is the shape the hypothesis is about. A Stage 1 that ranks by one score, or that prunes on
scratch with a safety margin of more than 3 words, would not have offered the 897's choices.

## 1. The exploratory ranking hypothesis

**H, the exploratory ranking hypothesis (CONJECTURE).** It concerns ordering and approximation
quality, not exactness. The exact criterion is the first section, and the certified two-sided
bounds that can serve it are in [pareto_bound_sets.md](pareto_bound_sets.md). H targets the optimal *value*
within a tolerance. Keeping *every* optimal schedule is not something dominance alone can promise
across contexts (section 11.1, mechanism (a)). It needs per-instance certified exclusions or proved
symmetry (mechanisms (b) and (c)). Fix the site classes of the 902-frontier plan (first three-bit address and its
carry, shared child/grandchild bank, shallow overlap). For each site, let Stage 1 compute an
epsilon-Pareto set over the demand vector

`d = (arithmetic equivalents, FLOW, LOAD, STORE, peak private scratch words, boundary latency matrix)`

with `epsilon = (1, 1, 1, 1, 8, 0)` and at most `K = 8` entries per site, plus a coverage ledger
(section 6.2). Then, on every held-out slice of at most 4 adjacent sites, the best joint choice
*restricted to front entries* is within **1 simulator cycle** of the best joint choice over *all*
enumerated alternatives, when both are realised by the same Stage 2.

H is falsified by any one of:

1. a held-out slice where the restricted optimum is more than 1 cycle worse;
2. more than 10% of sites needing `K > 8` to meet the epsilon target;
3. Stage 1 cost exceeding the Stage 2 cost it was meant to save (section 8).

H is deliberately weaker than "Stage 1 finds the optimum". It claims only that the front does not
lose the optimum, up to a stated tolerance, on a stated class.

## 2. Three kinds of comparison

These are different statements. Mixing them is the main hazard.

### 2.1 Dominance between alternatives (exact Pareto)

Each alternative `x` has one exact demand vector `d(x)`. `A` **dominates** `B` if
`d_k(A) <= d_k(B)` for every coordinate `k` and `<` for some. The **exact Pareto set** is the set of
non-dominated alternatives.

- It is defined only once every coordinate is a single exact number. Op counts per engine are
  (`scripts/emission_structure.py` calibrates them exactly from the emitter). Peak scratch and
  timing are not: they depend on the schedule.
- **THEOREM.** Exact dominance in aggregate `d` does not imply fewer simulator cycles in every
  context. Sketch: witness (b) is a counterexample. Section 3 gives a condition that does.

### 2.2 Dominance between certified envelopes

When a coordinate depends on realisation (shift decisions, placement, address layout), Stage 1 can
only certify an interval `[lo_k(x), hi_k(x)]`: every realisation of `x` has `d_k` inside it.
`A` **envelope-dominates** `B` if `hi_k(A) <= lo_k(B)` for every `k`.

- **THEOREM.** Envelope dominance implies that every realisation of `A` dominates every realisation
  of `B` in `d`. Sketch: `d_k(a) <= hi_k(A) <= lo_k(B) <= d_k(b)`.
- It is therefore exactly as weak as 2.1 about cycles. It is only stronger about *certainty*.
- Overlapping envelopes are **incomparable**, not "about equal". Both entries stay.
- An envelope is a certificate only within its scope (the model it was proved in, its pins). A
  "bound" from a model that relaxes nothing it needs to is a certificate; an estimate from a sample
  schedule is not (uncertainty note, D3 and D6).

### 2.3 Heuristic ranking

A score `h(x)` (weighted sum, learned cost, distance to the ideal point) orders alternatives.

- **SCOPED GUARANTEE.** None, beyond the scope of the score itself. A ranking may order
  *exploration*. It must never *delete*. Section 6.2 makes this an invariant.

### 2.4 Epsilon-Pareto (approximate)

A set `P_eps` is an **additive epsilon-Pareto set** if every exact non-dominated point `y` has some
`p` in `P_eps` with `d_k(p) <= d_k(y) + eps_k` for every `k`. (Multiplicative variants use
`(1 + eps) d_k(y)`. Additive suits integer counts.)

- **THEOREM (transfer to the capacity floor).** Let `floor(d) = max_e ceil(d_e / cap_e)` over
  engines `e`. If `p` epsilon-covers `y`, then `floor(d(p)) <= floor(d(y)) + max_e ceil(eps_e / cap_e)`.
  Sketch: `ceil((a + b) / c) <= ceil(a / c) + ceil(b / c)`, and `max` is monotone. With
  `eps_FLOW = 1` and FLOW capacity 1, the floor can move by 1 cycle.
- This transfers epsilon to the *floor*, a proxy for the ops of one emission
  (`docs/BOUND_GAP_ANALYSIS.md`, `scripts/schedule_report.py`). It does not transfer to simulator
  cycles. No Lipschitz bound from `d` to cycles is known, and witness (b) shows that none exists
  for aggregate `d`.

## 3. When can one alternative replace another for every context?

This is the only kind of pruning that is sound for the real objective with no further scope.

**Setting.** A *site* is a connected region with a fixed interface: typed inputs `I`, outputs `O`
(with lane maps), declared shared definitions, and memory effects. An *alternative* is an op
graph implementing it. A *local placement* `p` of an alternative fixes, relative to absolute
cycles:

- `u_e(p, t)`: slots used on engine `e` at cycle `t`;
- `first_i(p)`, `last_i(p)`: first and last read cycle of each input `i`;
- `vis_j(p)`: cycle at which each output `j` becomes visible;
- `W(p)`: the set of (scratch word, cycle) pairs it occupies, under an address map, counting
  private values and the words its outputs occupy from their write;
- `M(p)`: its memory operations with their cycles.

A *context* is everything else in the program: other ops, their placements and addresses,
availability of `I`, consumers of `O`.

**THEOREM (placement-wise substitution).** Suppose `A` and `B` implement the same interface (same
output values for every input satisfying the preconditions, proved e.g. by
`verification/ssa_equivalence.py`). Suppose that for every local placement `p_B` of `B` there is a
local placement `p_A` of `A` such that:

1. `u_e(p_A, t) <= u_e(p_B, t)` for every engine `e` and **every cycle** `t`;
2. `first_i(p_B) <= first_i(p_A)` and `last_i(p_A) <= last_i(p_B)` for every input `i`;
3. `vis_j(p_A) <= vis_j(p_B)` for every output `j`;
4. `W(p_A)` is contained in `W(p_B)` after renaming `A`'s private values onto words `B` used at
   those cycles, respecting 8-word vector alignment;
5. `M(p_A) = M(p_B)` (same memory ops at the same cycles), or both are empty.

Then for every feasible whole program containing `B`, swapping `p_B` for `p_A` gives a feasible
program with no more cycles. So `A` can replace `B` in every context.

*Proof sketch.* Keep the context fixed. (1) No engine exceeds capacity in any cycle, and `A` issues
only in cycles where `B` issued, so the last issue cycle does not grow. (2) Each input was
available by `first_i(p_B)`, hence by any later read. Its live range is not extended. (3) Every
consumer read `j` at or after `vis_j(p_B)`, hence after `vis_j(p_A)`. (4) The context used no word
that `B` occupied at that cycle, so `A`'s writes clobber nothing and its reads see its own values.
(5) Memory order is unchanged. Equivalence makes every output value the same. Simulation of the
stitched program then gives the same final memory in no more cycles. ∎

**Why aggregate dominance is not enough.** Conditions 1 to 4 are *per cycle and per placement*.
Aggregate demand is a sum over cycles (`sum_t u_e`) and a max over cycles (peak scratch). Summing
forgets *when* the demand falls. Condition 2 and 3 are per input and per output, not one critical
path length. Witness (b) has `d(A) < d(B)` in every aggregate coordinate, yet `B` is strictly
better in one context.

**CONJECTURE (converse, for unrestricted contexts).** If some placement `p_B` has no `p_A`
satisfying 1 to 5, there is a context where `B` is feasible at some cycle count and `A` is not.
Sketch: build a context that fills every slot and word `B` leaves free in a target window, makes
each input available exactly at `first_i(p_B)`, and reads each output exactly at `vis_j(p_B)`. Then
any `A` placement must fit inside `B`'s footprint. The gap is condition 5 and alignment: we have
not shown that such a context is realisable by legal ops of this ISA.

**OBSERVATION (by inspection of the definitions, not measured).** Condition 1 forces `A`'s ops into
cycles where `B` had ops. Between structurally different alternatives (different op graphs, as in
every site class of the 902 plan) we expect it to hold rarely, if at all. No pair has been tested
(R3 proposes an embedding check). So **exact, context-free pruning
removes almost nothing**. Real pruning must be **scoped**: to a context class (a pinned window, a
known boundary), or to a proxy objective (the floor). That scope must travel with the front entry.
Placement-wise substitution is not the only sound exclusion for cycles. Given a validated feasible
`U`, a family-specific lower bound `LB_family > U` proved for all completions of that family
excludes it while keeping every tied optimum. So does a strict non-optimality proof, or exact
expansion of the discarded representation into a retained one (section 11, R3 and R2).

## 4. Joint correlations: the ideal point is usually out of reach

The **ideal point** is the componentwise minimum over the front. The **nadir** is the
componentwise maximum over the front.

- **THEOREM.** If the ideal point is attained, it alone is the Pareto set. Sketch: it dominates or
  equals every point. Hence a front with two or more points has an unattainable ideal point.
- In witness (a) the composite (V, F) front is `(0,3), (2,2), (4,1), (6,0)`. The ideal `(0,0)` is
  unattainable.
- The coordinates are *jointly* constrained across sites. Shared definitions (a broadcast charged
  once), a shared bank lease, and shared scratch make the composite demand not a sum of per-site
  demands. A per-coordinate interval box `[min_k, max_k]` cannot express "fewer FLOW here forces
  more scratch there" (the uncertainty note's counterexample A is the same effect for counts).
- **THEOREM (additive coordinates compose).** If a composite coordinate is the sum of per-site
  coordinates, with independent choices, **no constraint coupling the choices of different sites**,
  and no shared charges, then every non-dominated composite
  uses only per-site non-dominated alternatives. Sketch: replacing a dominated site choice with
  its dominator keeps the plan feasible (no coupling) and dominates the composite. Without the
  coupling premise it fails: if site 1's dominator needs a layout that site 2's only option
  forbids, the per-site front leaves no feasible plan (section 11, R1 counterexample 5). The Z3
  model of section 10 has such a row (`A` and `B` share a table layout), so this theorem does not
  apply to it; that model computes the composite front directly, and its results stand.
- **THEOREM (the converse fails, and so does the theorem for max and timing).** A sum of per-site
  non-dominated points can be dominated. Example: site 1 has `{(0,3), (1,0)}`, site 2 has
  `{(0,1), (3,0)}`, all non-dominated per site. The composite `(0,3) + (3,0) = (3,3)` is dominated
  by `(1,0) + (0,1) = (1,1)`. For peak scratch (a max over time, of a sum over
  sites alive at that time) and for timing, a site-dominated choice can be required (witness (b)).
  Sketch: the counterexamples.

## 5. Tiny witnesses

Unit-time ops. A result is visible one cycle after issue. Engines `V` and `F`, one slot each per
cycle. Makespan = last issue cycle + 1. Every number below is checked by the script in 5.3.

### 5.1 Witness (a): fastest alone loses after composition

- Each of three sites `s0, s1, s2` takes `P` or `Q`.
- `P` = one `F` op. Alone: makespan **1**.
- `Q` = two chained `V` ops. Alone: makespan **2**.

By hand: `P` everywhere puts 3 ops on `F`: makespan 3. Two `P` and one `Q` puts 2 ops on each
engine, and `Q`'s chain fits in cycles 0 and 1: makespan **2**. One `P` and two `Q` puts 4 ops on `V`:
4. So the per-site winner `P` loses by one cycle when chosen everywhere.

Lessons:

- Per-site "fastest" is a heuristic ranking (2.3). It is not a dominance.
- `P` and `Q` are mutually non-dominated in `(V, F)`: `(0,1)` against `(2,0)`. An exact front keeps
  both. Stage 2's joint choice picks the mix.

### 5.2 Witness (b): aggregate dominance, but the dominated form is needed

This is the shape of R17 (`--index-early-terms`, `docs/CRITICAL_PATH.md`;
proof `R17-index-early-terms` in `verification/rewrites.py`): `V - (2n + bit) = madd(n, -2, V) - bit`.

- Interface: inputs `n`, `V`, `bit`; output `y`.
- `A`: `a1 = 2n + bit` (one multiply-add), `a2 = V - a1`. Two `V` ops. Longest path 2.
- `B`: `c = broadcast(-2)`, `b1 = madd(n, c, V)`, `b2 = b1 - bit`. Three `V` ops. Longest path 3.

`A` strictly dominates `B` on every aggregate: ops (2 < 3), `F` (0 = 0), longest path (2 < 3).

- Context 1: `bit` arrives at cycle 2. `A`: `a1` at 2, `a2` at 3, makespan **4**. `B`: `c` at 0,
  `b1` at 1, `b2` at 2, makespan **3**. `B` wins.
- Context 2: `bit` arrives at 0, plus two independent `V` ops. `A`: 4 `V` ops, makespan **4**.
  `B`: 5 `V` ops, makespan **5**. `A` wins.

So neither replaces the other (section 3). If the `-2` broadcast is shared with other sites (the
setup field of section 7), `B`'s marginal cost falls to 2 ops and the aggregate gap closes, so
even the aggregate comparison depends on what else is chosen. The deciding quantity is the **latency from `bit` to
`y`**: 2 for `A`, 1 for `B`. The aggregate longest path (`max` over inputs) hides it. A front entry
needs the per-input to per-output latency matrix, not one depth number.

The repository records the same pattern at scale (OBSERVATION, `docs/CRITICAL_PATH.md`): R17 final
costs one extra op and takes one cycle off the tail bound `q`; with the greedy it gives 1,038
against 1,039 on the index plan, and 1,031 against 1,030 on the path plan. Same rewrite, opposite
sign, depending on context.

### 5.3 Script and output

Pure Python, exact by backtracking. It is not a repository file. The weighted-sum part belongs to
section 6.1.

```python
import itertools

CAP = {"V": 1, "F": 1}


def makespan(ops):
    """ops: name -> (engine, release, [preds]). Unit time, latency 1. Exact by backtracking."""
    names = list(ops)  # given in topological order
    lb = max(len([o for o in ops.values() if o[0] == e]) for e in CAP)
    for T in range(lb, 20):
        use, st = {}, {}

        def place(i):
            if i == len(names):
                return True
            n = names[i]
            eng, rel, preds = ops[n]
            est = max([rel] + [st[p] + 1 for p in preds])
            for t in range(est, T):
                if use.get((eng, t), 0) < CAP[eng]:
                    use[eng, t] = use.get((eng, t), 0) + 1
                    st[n] = t
                    if place(i + 1):
                        return True
                    use[eng, t] -= 1
            return False

        if place(0):
            return T
    raise ValueError


# Witness (a): P = one F op; Q = two chained V ops. Three sites.
def site(s, c):
    if c == "P":
        return {s + "p": ("F", 0, [])}
    return {s + "q1": ("V", 0, []), s + "q2": ("V", 0, [s + "q1"])}

print("(a) alone: P", makespan(site("x", "P")), " Q", makespan(site("x", "Q")))
for combo in itertools.product("PQ", repeat=3):
    ops = {}
    for i, c in enumerate(combo):
        ops.update(site("s%d" % i, c))
    v = sum(1 for o in ops.values() if o[0] == "V")
    f = sum(1 for o in ops.values() if o[0] == "F")
    print("   ", "".join(combo), "V=%d F=%d makespan=%d" % (v, f, makespan(ops)))

# Witness (b): R17 shape. A: a1 = 2n+bit, a2 = V-a1. B: c = bcast(-2), b1 = madd(n,c,V), b2 = b1-bit.
def alt(name, r_bit):
    if name == "A":
        return {"a1": ("V", r_bit, []), "a2": ("V", 0, ["a1"])}
    return {"c": ("V", 0, []), "b1": ("V", 0, ["c"]), "b2": ("V", r_bit, ["b1"])}

print("(b) totals: A V=2 depth=2, B V=3 depth=3")
for r_bit, extra in [(2, 0), (0, 2)]:
    for name in "AB":
        ops = alt(name, r_bit)
        for k in range(extra):
            ops["ctx%d" % k] = ("V", 0, [])
        print("    bit release %d, %d context V ops: %s makespan=%d"
              % (r_bit, extra, name, makespan(ops)))

# Weighted sum vs epsilon-constraint on three discrete points (a, f); true cost max(a, f).
pts = [(0, 10), (10, 0), (6, 6)]
chosen = set()
for k in range(0, 101):
    w = k / 100
    chosen.add(min(pts, key=lambda p: (w * p[0] + (1 - w) * p[1], p)))
print("weighted sum ever picks:", sorted(chosen))
print("max(a,f):", {p: max(p) for p in pts})
front, eps = [], 10**9
while True:
    feas = [p for p in pts if p[1] <= eps]
    if not feas:
        break
    best = min(feas, key=lambda p: (p[0], p[1]))
    front.append(best)
    eps = best[1] - 1
print("epsilon-constraint finds:", front)
```

Output (re-run; matches the text):

```text
(a) alone: P 1  Q 2
    PPP V=0 F=3 makespan=3
    PPQ V=2 F=2 makespan=2
    PQP V=2 F=2 makespan=2
    PQQ V=4 F=1 makespan=4
    QPP V=2 F=2 makespan=2
    QPQ V=4 F=1 makespan=4
    QQP V=4 F=1 makespan=4
    QQQ V=6 F=0 makespan=6
(b) totals: A V=2 depth=2, B V=3 depth=3
    bit release 2, 0 context V ops: A makespan=4
    bit release 2, 0 context V ops: B makespan=3
    bit release 0, 2 context V ops: A makespan=4
    bit release 0, 2 context V ops: B makespan=5
weighted sum ever picks: [(0, 10), (10, 0)]
max(a,f): {(0, 10): 10, (10, 0): 10, (6, 6): 6}
epsilon-constraint finds: [(0, 10), (6, 6), (10, 0)]
```

## 6. Generating fronts

### 6.1 Epsilon-constraint against one weighted sum

- **Weighted sum.** Minimise `sum_k w_k d_k` for a few weight vectors.
- **THEOREM.** For any positive weights, the minimiser is a *supported* point: a non-dominated
  point on the lower convex hull of the attainable set. A non-dominated point strictly above the
  hull is never the unique minimiser for any weights. Sketch: if `y` lies strictly above the
  segment between hull points `p` and `q`, then `w . y > min(w . p, w . q)` for every `w > 0`.
- Example (5.3): points `(0,10)`, `(10,0)`, `(6,6)` in (arithmetic, FLOW). All three are
  non-dominated. `(6,6)` has weighted sum `6` against `min(10w, 10(1-w)) <= 5`. No weight picks it.
  Yet with a max-like true cost (`max(a, f)`, the shape of a capacity floor) it is the best by 4.
- Discrete choice sets are where unsupported points live. Our sites are discrete.
- **Epsilon-constraint.** Minimise one coordinate subject to `d_k <= eps_k` on the others, then
  tighten. **THEOREM (bi-objective, integer).** Minimise `d_1` lexicographically then `d_2`, subject
  to `d_2 <= eps`; set `eps` to the found `d_2 - 1`; repeat until infeasible. This enumerates
  exactly the non-dominated set, supported or not, in `N + 1` solves for `N` points. Sketch: each
  solve returns the non-dominated point with largest `d_2` below the previous one; integrality
  means no point is skipped. (The method is due to Haimes and to Chankong and Haimes, from
  recollection; the repo has no implementation.)
- For `p >= 3` coordinates the number of solves grows with the number of boxes that must be split.
  **CONJECTURE / recollection.** Box-splitting methods (Kirlik and Sayın, 2014) need on the order of
  `N^(p-1)` solves in the worst case. Not checked against the paper here.

### 6.2 Lazy expansion with a coverage ledger

Stage 1 cannot afford a full front for every site. It can afford to be *honest about what it did
not compute*.

- The **ledger** partitions the (discretised) coordinate space of each site into boxes. Each box is
  in one state: `open` (not examined), `point` (a non-dominated alternative found, with its
  envelope), `empty` (proved: no alternative of this site has `d` in the box, within the proof's
  scope), `dominated` (inside the *strict* dominance cone of a found point; a box holding vectors equal to a
  found point is a tie class and stays with that point), or `unknown` (a solve hit its budget).
- **Rule 1.** A ranking may choose *which* open box to examine next. It may not change any box's
  state.
- **Rule 2.** `unknown` is never `empty` (uncertainty note, D5).
- **Rule 3.** A box may be closed without examination only by a sound bound against the primary
  objective: e.g. every program using an alternative in this box has a floor strictly above the
  validated incumbent's simulator cycles `U`. (The floor is a valid lower bound for the ops of that
  emission; `scripts/schedule_report.py`.) With `floor > U` every tied optimum is kept. A rule
  with `floor >= U` keeps only the value, through the incumbent (first section, strict query).
- **THEOREM (recall invariant).** Under rules 1 to 3, every non-dominated alternative of the site
  lies in a `point` box's epsilon neighbourhood, or in an `open` or `unknown` box, or in a box
  closed by rule 3 (and then cannot beat the incumbent). Sketch: induction over ledger updates;
  each update closes a box only by finding a point, proving emptiness, dominance by a found point,
  or a sound bound.
- **Coverage** is reported as the fraction of the space's boxes that are not `open` or `unknown`.
  It is a statement about Stage 1's work, not about quality.

### 6.3 Frontier explosion and cost

- **THEOREM (size bound).** With integer coordinates in ranges `R_1..R_p`, a front has at most
  `prod_{k >= 2} (R_k + 1)` points. Sketch: at most one non-dominated point per value of
  `(d_2..d_p)`. With epsilon boxes, replace `R_k + 1` by `ceil(R_k / eps_k) + 1`.
- Per site this is small. For an address site the FLOW range is 0 to 3 and the arithmetic range a
  few equivalents (the local-only 902-frontier study README at `2a38b49`, section "Ranked
  representation opportunities"), so its (arith, FLOW) front has at most 4 points.
- Across sites it is not. **THEOREM.** A composite front over `n` sites with `k` alternatives each has
  at most `min(k^n, size bound on the composite ranges)` points. Sketch: there are `k^n`
  combinations, and the size bound applies to any set of integer vectors. Whether `k^n` is
  approached here is not known.
- Consequence (**CONJECTURE**). Stage 1 should publish per-site (or per-small-region) fronts and
  *not* compose them. Composition is Stage 2's job, because Stage 2 sees time.

### 6.4 Stop criteria

Stage 1 stops on the first of:

1. **Epsilon.** Every box at granularity `eps` is closed.
2. **Coverage.** All open boxes are closed by rule 3 against the incumbent.
3. **Budget.** A deterministic-time budget (`--cpsat-deterministic-time` style, so runs are
   reproducible) is spent. Open and unknown boxes stay open in the ledger and travel to Stage 2.

Only stops 1 and 2 support "the front is complete to epsilon". Stop 3 supports "the front contains
these points".

## 7. Interface to Stage 2

Stage 2 jointly chooses one entry per site, binds shared definitions and layouts, and realises
issue cycles and addresses. Its objective is simulator cycles of the whole program. It may always
choose the incumbent cover so it cannot regress: the verified 897 witness
([897-witness](897-witness/README.md)), or 902 from the plan on `main`.

A front entry must carry:

| Field | Content | Why |
|---|---|---|
| Interface | Typed inputs and outputs, lane maps, representation and layout, memory effects, declared shared definitions it activates | Section 3: only same-interface entries are alternatives. Section 4: shared charges are how composites stop being sums |
| Certified envelope | `[lo, hi]` per coordinate: arithmetic, FLOW, LOAD, STORE, private scratch peak, and the **input-to-output latency matrix**. Each with its scope: the model it was proved in, pins, target | Witness (b): one depth number is not enough. 2.2: envelopes, not points |
| Setup | Shared definitions (broadcasts, constants, bank addresses) with a sharing key, charged once by Stage 2 | README "Cover and price": charge an invariant exactly once |
| Witness | An SSA fragment, its equivalence proof reference (`verification/ssa_equivalence.py`), and one local placement that attains the `hi` end of the envelope | A certificate without a witness may be empty; a witness without a proof may be wrong |
| Every choice per vector | All choices that share the entry's vector, or one per *proved* automorphism class, or a ledger box for the unlisted ones | Equal vectors can have different best makespans, so one representative per vector can lose even the optimal value (section 11, R1 THEOREM 4, R2 example (c)) |
| Ledger | The site's open and unknown boxes | 6.2: Stage 2 must know what was not explored, and may request expansion of a box |

**SCOPED GUARANTEE.** If every entry's equivalence proof holds and Stage 2 validates the stitched
kernel (`verification/kernel_dataflow.py`, `scripts/check_upstream.sh --strict`), any kernel Stage 2
returns is correct. Its cycles are an upper bound on the optimum. Nothing in the front proves a
lower bound on cycles except entries closed by rule 3.

## 8. Suggested evaluation

All offline, on saved artifacts. No full-kernel solver runs.

1. **Slices.** Take held-out slices of 2 to 4 adjacent sites from the 902 plan's classes: shared
   bank sites (32 groups) and shallow-overlap spans (64 spans). Hold out slices whose sites were
   not used to tune epsilon or `K`.
2. **Ground truth.** For each slice, enumerate *every* alternative per site (a few per site, so at
   most a few hundred combinations), and realise each combination with a bounded window solve with
   the surrounding kernel pinned (`scripts/window_optimality_probe.py`,
   `docs/WINDOW_OPTIMALITY_PROBE.md`; 30 s, one worker, deterministic time). This gives the
   best cycles over all combinations *in that pinned context*.
3. **Front run.** Build per-site fronts and ledgers. Realise only front combinations.
4. **Compare.** Restricted best against full best. Also against two baselines: one weighted sum
   (6.1), and fastest-alone (witness (a)).
5. **Spot check.** Stitch the slice winner into the whole kernel and simulate. Pinned-context gains
   are scoped to the pins (uncertainty note, example 2), so a whole-kernel run is the only
   confirmation.

Costs (**CONJECTURE**, estimates): per slice, ground truth is at most `k^n` window solves (`k <= 4`,
`n <= 4`: 256 x 30 s, about 2 hours single-threaded); the front run should be one tenth of that.
Stage 1 per site is `N + 1` small solves (6.1). Split-against-monolith ratios (for example PPD's
3 to 6x, or "Stage 1 at 61 to 71 percent of the monolith") compare different scopes unless both
sides use exactly the same model, bounds and pins. Quote them with their scope, never as a general
speed-up.

Falsifiers:

- H's three conditions (section 1).
- The weighted-sum baseline matches the front on every slice. Then the front buys nothing.
- The pinned-window ranking disagrees with the whole-kernel simulation on the slice winner in more
  than one slice out of five. Then the evaluation itself is not measuring the right thing, and
  the result is inconclusive.

## 9. Counterexample-guided diagnostic

What to conclude when a plan Stage 1 left off the front wins.

**Definition.** A **reversal** is a pair of plans `X` and `Y` with all of the following:

- Stage 1 left `X` off the front because `Y` dominated it, in Stage 1's coordinates and scope;
- both are realised in the **same external context** (same surrounding kernel and the same pins);
- Stage 2 solved each to **proved optimality** (not FEASIBLE, not a timeout);
- `X` is **verified**: proved against its SSA program and passing simulation
  (`verification/kernel_dataflow.py`, `scripts/check_upstream.sh --strict`);
- `X` takes strictly fewer simulator cycles than `Y`.

If `X` beats every front plan, each of its dominators gives such a pair.

**THEOREM.** A reversal shows that at least one of these assumptions failed for that pair:

- the dominance coordinates are **incomplete** (they miss a quantity that matters);
- the dominance **scope** does not cover this context;
- cycles are **not monotone** in the coordinates.

*Sketch.* If the coordinates were complete, the scope covered the context and cycles were
monotone, then `d(Y) <= d(X)` would give `opt(Y) <= opt(X)`, contradicting `opt(X) < opt(Y)`.
Witness (b), context 1, is a reversal: `X = B`, `Y = A`, and the coordinates are incomplete.

**THEOREM (things that are not reversals).**

- **A missed unsupported point.** Here `X` is not dominated by any plan, but a weighted sum never
  picked it (section 6.1). That is a frontier-discovery failure, not a reversal. If `X` lay in a box
  the ledger had closed, the recall invariant of section 6.2 was broken. That is a bug in Stage 1,
  not evidence about the coordinates.
- **A timeout.** If Stage 2 stopped on its budget for `Y`, then `Y`'s cycles are only an upper bound
  on `opt(Y)`. `X` winning shows nothing about dominance (uncertainty note, D5).
- **An epsilon loss.** Here `X` was epsilon-covered by `Y` but not dominated. If `X` wins by no more
  than the stated approximation allows, that is the declared epsilon error. It is not a reversal.

Sketch: in each case one premise of the definition is missing.

**Procedure on a reversal (SCOPED GUARANTEE: it changes only Stage 1's coordinates or scope, never
the objective).**

1. **Log the pair.** Record the winner `X`, the front plan `Y` that dominated it, both envelopes,
   both Stage 2 witnesses and the context.
2. **Find what changed.** Look for a context fact or a coordinate that separates them: an input
   arrival time, a window with no free slots, a scratch word, a shared definition. Compare the two
   placements cycle by cycle against the conditions of section 3. The first condition that fails
   points to the missing quantity.
3. **Add the smallest fix.** Propose the smallest missing variable or conditional interface that
   would have kept `X` on the front. For witness (b) this is the input-to-output latency matrix.
   Prefer a conditional field (valid only when a stated context holds) to a new global coordinate.
4. **Validate it on held-out pairs.** Check pairs not used to find the fix: the new coordinate must
   prevent the reversal there without new reversals appearing.
5. **Watch the cost.** Measure front size per site and Stage 1 solve cost before and after. Every
   new coordinate raises the size bound of section 6.3. A fix that inflates fronts past `K` counts
   against hypothesis H (section 1, falsifier 2).

Keep the single objective: simulator cycles. A reversal is evidence about the proxies, not a
reason to change the objective. Change the objective only if the problem itself changes.

## 10. Executable Z3 frontier proofs

Script: `docs/research/stage1_pareto_z3_demo.py` (research demo, used by no build or test). Run it
with `uv run python docs/research/stage1_pareto_z3_demo.py` (z3-solver is a dev dependency). It
reuses the points of section 6.1, now produced by a plan space instead of listed by hand.

**Model.** Two sites. Each picks `A = (0,5)`, `B = (5,0)` or `C = (3,3)` in (arithmetic, FLOW).
`A` and `B` use incompatible layouts of one shared table, so a plan cannot mix them. The plan's
vector `f(x)` is the sum of its two site vectors. The coupling is what keeps `(6,6)` (plan `CC`)
non-dominated: without it, `AB = (5,5)` would dominate it.

**What it checks.**

1. **Feasibility witness.** For each listed `p`: is there a feasible `x` with `f(x) = p`? SAT, with
   the plan as the model.
2. **Exact nondomination.** For each listed `p`: is there a feasible `x` with `f(x) <= p`
   componentwise and `f(x) != p`? UNSAT means nothing strictly dominates `p`.
3. **Global coverage.** Is there a feasible `x` such that, for *every* listed `p`, some
   `f_i(x) < p_i`? UNSAT means every feasible vector is weakly dominated by a listed point: the list
   is complete. On the list without `(6,6)` it is SAT and returns `(6,6)`, plan `CC`, which is the
   only uncovered vector. That is the unsupported point no weighted sum picks.
4. **Totals miss timing (witness (b)).** On totals (V ops, longest path), the front `{A = (2,2)}`
   is complete: coverage is UNSAT, so `B = (3,3)` is off the front. With `bit` released at cycle 2
   and one V slot per cycle, plan `A` cannot finish in 3 cycles (UNSAT), and plan `B` can (SAT). This
   is a reversal in the sense of section 9, found by Stage 2 and invisible to the totals.
5. **All-optima criterion.** Part 3 runs the exact test of the first section on witness (a).

Output (z3 4.15.8; run twice, identical):

```text
Part 1: two sites, options A=(0,5) B=(5,0) C=(3,3), A/B incompatible; f = (arith, flow)
1. feasibility witness for each listed point (expect sat):
    (0, 10) sat plan AA
    (3, 8) sat plan CA
    (6, 6) sat plan CC
    (8, 3) sat plan BC
    (10, 0) sat plan BB
2. strict nondomination: feasible f <= p, f != p (expect unsat):
    (0, 10) unsat
    (3, 8) unsat
    (6, 6) unsat
    (8, 3) unsat
    (10, 0) unsat
3. coverage: exists feasible x with, for every listed p, some f_i(x) < p_i
    full front: unsat (unsat = every feasible vector is weakly dominated by a listed point)
    front without (6, 6): sat witness (6, 6) plan CC
    all uncovered vectors: [(6, 6)]
realisations per vector (many plans, one vector):
    (0, 10) ['AA']
    (3, 8) ['AC', 'CA']
    (6, 6) ['CC']
    (8, 3) ['BC', 'CB']
    (10, 0) ['BB']
weighted sum (w = 0.00 .. 1.00) ever picks: [(0, 10), (10, 0)]

Part 2: witness (b). Totals (V ops, longest path): A=(2,2), B=(3,3)
    coverage of totals by front {A=(2,2)}: unsat (unsat = complete)
    plan A makespan <= 3: unsat -
    plan A makespan <= 4: sat [('a1', 2), ('a2', 3)]
    plan B makespan <= 3: sat [('b1', 1), ('b2', 2), ('c', 0)]
    plan B makespan <= 4: sat [('b1', 1), ('b2', 2), ('c', 0)]

Part 3: all-optima criterion on witness (a); projection = site choices (e.g. 'PPQ')
    validated upper bound U = 2 from plan QPP
    any schedule with makespan <= 1: unsat (so U = OPT = 2)
    all optimal schedules: 6, projections: {'PPQ': 2, 'PQP': 2, 'QPP': 2}
    retained {PPQ,PQP,QPP}     cycles <= U: unsat -
    retained {PPQ,PQP,QPP}     cycles <  U: unsat -
    retained {PPQ}             cycles <= U: sat   PQP makespan 2
    retained {PPQ}             cycles <  U: unsat -
    retained {PPP}             cycles <= U: sat   QPP makespan 2
    retained {PPP}             cycles <  U: unsat -
    loose bound U = 3, retained {PPQ,PQP,QPP} cycles <= U: sat PPP makespan 3
```

**What the proofs mean, and do not.**

- **THEOREM (scope).** Items 1 to 3 hold for this model. Its integer domains are fixed: each site
  choice is in `{0,1,2}`, and `0 <= arith, flow <= 10`. That bound is a model constraint and binds
  nothing here, since the largest sum is 10.
- **Ties.**
  - Nondomination (item 2) is strict: `<=` everywhere and `!=` somewhere. Two plans with equal
    vectors do not dominate each other.
  - Coverage (item 3) is weak: a vector equal to a listed point counts as covered.
  - The front is a set of vectors, so duplicate vectors count once *as vectors*. The choices behind
    a vector must all be kept (next bullet).
- **Vectors, not realisations.** The proofs are about objective *vectors*. Many plans can map to
  one vector: `(3,8)` is both `AC` and `CA`, and `(8,3)` is both `BC` and `CB`. A complete front of
  vectors says nothing about which realisation Stage 2 needs. In a real context `AC` and `CA` place
  the cheap site differently, and only one may fit. One witness per vector is therefore not
  enough: equal vectors can have different best makespans, and a one-representative front can lose
  even one optimal witness (section 11, R1 THEOREM 4 and counterexample 1; R2 example (c)). A front
  entry keeps every choice per vector, or one per proved automorphism class (section 7).
- **Statuses.** SAT comes with a model, which can be checked independently. UNSAT is a proof
  relative to the encoded constraints. UNKNOWN (a timeout or an incomplete theory) proves nothing
  (uncertainty note, D5). None of these runs returned UNKNOWN.
- **Conditional on the interface.** Every UNSAT is conditional on the modelled interface,
  coordinates and coupling rows. Part 1 proves the front complete *in (arithmetic, FLOW)*. Part 2
  shows that a front complete in one set of coordinates (totals) can still lose to an off-front
  plan once timing is modelled. Proving a front complete does not make its coordinates sufficient.
- **OBSERVATION.** The weighted-sum scan picks only the two extremes. `(3,8)`, `(6,6)` and `(8,3)`
  are all unsupported (each has `arith + flow > 10`), so the scan misses three of the five points.

## 11. Independent reviews (consolidated)

Three reviewers examined this note independently, each on its own branch, before reading the
others. The question put to them: if Stage 2 may choose only Pareto-optimal Stage 1 choices, does
it recover every optimal schedule, or at least the optimal value? Their signed verdicts follow,
shortened, with two coordinator corrections applied, organised by the mechanism each is about. The full reviews are on local-only branches,
not on GitHub, and are not part of this note. They are identified below by branch name and commit.

| Review | Local-only branch | Commit | File on that branch |
|---|---|---|---|
| R1 formal | `research/pareto-review-r1-formal` | `c580c5e8` | `docs/research/pareto_review/r1_formal.md` |
| R2 adversarial | `research/pareto-review-r2-adversarial` | `6fc122a8` | `docs/research/pareto_review/r2_adversarial.md`, `scripts/research/pareto_review/r2_adversarial.py` |
| R3 applicability | `research/pareto-review-r3-applicability` | `0e7aaf07` | `docs/research/pareto_review/r3_applicability.md` |

### 11.1 Three mechanisms of exclusion

The verdicts below are about three mechanisms. They have different guarantees, so they are kept
apart.

- **(a) Context-independent, Pareto-only exclusion.** Drop a choice because another dominates it in
  the Stage 1 coordinates, and apply that one retained set in every context.
  - It keeps the optimal value and one optimal witness only where cycles are weakly monotone in the
    coordinates (R1 THEOREM 6), or in every context for a substitution order (R1 THEOREM 9,
    section 3).
  - It offers no general all-optima guarantee. All the "no" verdicts below are about (a).
- **(b) Instance-specific certified exclusion.** Drop a choice family on one instance because a
  proof shows it has no schedule with cycles `<= U`, for a validated `U`. The proofs that qualify:
  - a family lower bound `LB_family > U`, or in two-sided form `U(A) < L(B)` (first section,
    "Two-sided bounds"; [pareto_bound_sets.md](pareto_bound_sets.md));
  - a strict non-optimality proof;
  - exact expansion of the discarded representation into a retained one.

  Per instance this keeps *every* optimal schedule: it is exactly the first section's UNSAT
  `Q_le(R, U)`. With a threshold that excludes at `>= U`, only the value is kept.
- **(c) Reversible symmetry.** Keep one representative per *proved* automorphism class (R1 THEOREM
  5; `scheduler_rs/src/cpsat_scheduler/group_symmetry.rs`). The others are regenerated by applying
  the automorphisms. This keeps all optima up to regeneration (first section, "Many-to-one
  projections"). Equal vectors are not a proved symmetry (R1 THEOREM 4).

**OBSERVATION (MEASURED, SCOPED).** One measurement of mechanism (b) is reported by ppd-oracle,
local-only branch `research/ppd-l5`, commit `843db966`. On all 6 adversarial PPD instances, the tie-preserving
PPD prune with a validated `U` left open exactly the oracle's optimal macro-state set: the same set,
not just the same count. The scope is those 6 instances in the PPD instance model. It is not a
statement about the kernel. I did not re-run it.

### 11.2 Verdicts

**R1, formal (reviewer 1, rs-uncertainty), commit `c580c5e8`.**

- Under mechanism (a), Pareto restriction does not in general recover every optimal schedule.
- Qualifications, as the theorems state them:
  - **THEOREM 7** gives strict monotonicity as *sufficient* for all-optima on one instance, not
    necessary. By R1 THEOREM 2, the exact per-instance condition is that every optimal choice is in
    the retained set.
  - **THEOREM 8** ("prune nothing") assumes two things:
    - one *fixed* retained set used in all contexts of a family;
    - a context in that family where every choice has the same best makespan (slack for every
      choice).

    It says nothing against mechanism (b), whose retained set is per instance.
- It can keep the optimal value and one optimal witness, which are the same target for an exact
  Stage 2 (THEOREM 1):
  - per instance, under weak monotonicity (THEOREM 6);
  - in every context, for a substitution order (THEOREM 9).
- Aggregate coordinates are not a substitution order (counterexample 3, which is witness (b)).
- Fronts keep every choice per vector, or one per proved automorphism class (THEOREMS 4, 5, i.e.
  mechanism (c)).
- Fronts declare sharing and cross-site rows (counterexamples 4, 5).

**R2, adversarial (reviewer 2, l2-materialise), commit `6fc122a8`, re-signed.**

- Under mechanism (a), dominance drops the optimal schedules of dominated choices even when the
  value survives (example (b): 3 of 6 kept).
- It can lose the value itself when the coordinates miss an interface quantity (example (a), 4
  against 3).
- A one-witness-per-vector front loses either one, depending on the tie-break (examples (c), (c')).
- Re-signed wording (correction 2): **"Pareto dominance ALONE offers no general all-optima
  guarantee."** Schedule-completeness needs a proof that each excluded choice has no schedule with
  cycles `<= U` (for example a family `LB > U`), or exact expansion. That is mechanism (b).

**R3, applicability (reviewer 3, cap-880), commit `0e7aaf07`.**

- Restricting Stage 2 to aggregate-Pareto choices (mechanism (a)) is not proved lossless in our
  compiler. Aggregate coordinates omit latency and time-local supply, and scratch is a schedule
  output.
- Revised (correction 3): exclusion is valid with any proof over all completions. Mechanism (b)
  qualifies:
  - Given a validated `U`, `LB_family > U` excludes a family and keeps every tie.
  - `U` need not be below every family's floor, only below the excluded family's bound.
- Placement-wise substitution is therefore not the only cycle-sound relation.
- Today's 902-class family floors are 890 to 895 simulator cycles, against `U = 897` simulator
  cycles (including the two standalone pauses), so nothing is excluded *yet*. The floors are
  l4-presolve's lower bounds. Any comparison must use one unit.
  The rule is sound.
- Use fronts and the idle and supply profiles to *rank* Stage 2 work and to choose slices to
  enumerate.
- R3 also cites PPD's Stage 1 at 61 to 71 percent of the monolith's size, and a best case of 3 to
  6x. Those numbers compare PPD's scopes. They carry over only to a comparison with the same model,
  bounds and pins (section 8).

### 11.3 Evidence from our builds (EMPIRICAL)

**OBSERVATION** (R3; the 81 rows are in this repository as
[897-witness/residual.csv](897-witness/residual.csv), and I recomputed the counts and the front below
from it):

- All 81 choices of `{a, b, c}` at four address sites were built with the shaped greedy: 897 twice,
  898 77 times, 899 twice.
- The (cycles, peak scratch) front has two points: `(897, 1,533)` and `(898, 1,461)`.
- Groups 4 to 31 were fixed to `b` heuristically by the pilot. Only groups 0 to 3 vary.
- The counts `a = 2, b = 30, c = 0` *describe* the two observed winners. They are not a proved
  quota: imposing them, or fixing groups 4 to 31, on the global search would need a proof over all
  competitive schedules (first section, "Count intervals").
- These are **greedy cycles, not proved optima**. A (cycles, scratch) trade-off on its own is not
  a reversal (section 9). Section 9 needs a comparator that *dominates* in Stage 1 coordinates. The
  only such comparators are:
  - `cabb` for `aabb`, and `cbab` for `abab`, both of which swap form `a` for form `c` at group 0;
  - both measured 898 simulator cycles at a 1,525-word peak in residual.csv.
- Why they dominate. By the site catalog's counts (l4-presolve), `c` at group 0 changes FLOW by −1
  and leaves arithmetic unchanged, because the remaining `a` (group 1, or group 2 in `abab`) still
  reads the broadcast of 3. That gives
  about `(6,658.75, 847)` against the 897's `(6,658.75, 848)`.
- For `cabb` the vector is now **measured** (ov-e-address, one build with the same harness as
  `aabb`, simulator-checked on both layouts with 2 seeds; local-only, see 11.6). The measurement
  matches the catalog in arithmetic and FLOW: `(6,658.75, 847)`, with a 1,525-word peak. So `cabb`
  weakly dominates the 897 on (arithmetic, FLOW, peak), and is slower: 898 against 897. For `cbab`
  the vector is still **DERIVED** from catalog counts; residual.csv records only cycles and peak.
- So `aabb` against `cabb`, and `abab` against `cbab`, are *reversal candidates* only. Section 9
  also needs Stage 2 proved optimal on both sides, and these are greedy cycles.
- This shows that particular filters (one score, or a scratch margin above 3 words) would not have
  offered the 897 choice on this slice. It does not prove that any restriction loses a global
  optimum.

### 11.4 One verified example: ties keep the value and lose schedules (R2 example (b))

- `A` is one `V` op. `B` is two chained `V` ops.
- In (V ops, F ops, longest path), `(1,0,1) < (2,0,2)`, so `B` is strictly dominated and pruned.
- A context `F` chain `k0 -> k1 -> k2` fixes the makespan at 3 for either choice.
- By hand:
  - `A` has 3 optimal schedules (`x` at cycle 0, 1 or 2).
  - `B` has 3 (`y1 < y2` within cycles 0 to 2: `(0,1)`, `(0,2)`, `(1,2)`).
  - The restriction keeps the value 3 and 3 of the 6 optimal schedules.
- This is mechanism (a) failing for all-optima in a slack context (R1 THEOREM 8, smallest form). It is also the first section's criterion
  failing: `Q_le({A}, 3)` is SAT, through any `B` schedule.

Check: `scripts/research/pareto_review/r2_adversarial.py` at `6fc122a8`. It enumerates each case
twice, once exhaustively in Python and once with Z3 blocking clauses, asserts that the two agree,
and exits non-zero on any failed check.

- I extracted it with `git show` and ran it twice: identical output, exit 0, `ALL CHECKS PASSED`.
- The section for this example, verbatim:

```text
== (b) ties: dominance keeps the optimal value, drops optimal schedules
   choice A: Stage 1 vector (1, 0, 1) [PARETO]  best makespan 3  optimal schedules 3
        k0@0 k1@1 k2@2 x@0
        k0@0 k1@1 k2@2 x@1
        k0@0 k1@1 k2@2 x@2
   choice B: Stage 1 vector (2, 0, 2) [dominated]  best makespan 3  optimal schedules 3
        k0@0 k1@1 k2@2 y1@0 y2@1
        k0@0 k1@1 k2@2 y1@0 y2@2
        k0@0 k1@1 k2@2 y1@1 y2@2
   optimum 3; restricted to Pareto choices: 3; optimal schedules kept 3 of 6
   OK   Pareto set = {A}
   OK   optimal value 3 is kept by the restriction
   OK   3 optimal schedules each (A: x at 0/1/2; B: y1<y2 in 3 cycles)
   OK   restriction keeps 3 of 6 optimal schedules
```

### 11.5 Worked examples: a bounded Stage 2 keeps every optimal encoding plan (MEASURED, SCOPED)

#### Example 1: iso4, a bound that pins a site

Source: local reproducibility commit `7b3ebec9`, local-only branch `study/joint-count-bounds`. Reproduce with
`python -m scripts.ppd.check_bounded_stage2`; the write-up is `docs/research/ppd/joint_count_bounds.md`
on that branch. Commit `3e0c6b5c` on the same branch adds example 2, and the same command prints
both. The coordinator reproduced both; I did not re-run either. The branch is not pushed.

**Instance.**

- The kernel-derived iso4 slice: 4 address sites, each with encodings `a`, `b` or `c`.
- The instance's own resources, with exact scratch.
- Inclusive cutoff `U = 43`, a validated witnessed cost. Inclusive (`<= U`) keeps ties.

**The certified Stage 1 bound (mechanism (b), two-sided form).** It is the existing Stage 1
load-capacity row (PPD lane 2, local-only branch `research/ppd-l2`, commit `e33cf882`), joined to the
s2-fold builder (local-only branch `research/ppd-s2-fold`, commit `3838e5dd`).

- Site 1990 has 8 compulsory loads, and the machine issues 2 loads per cycle.
- Under `a` or `c`, the readers of those loads are released no earlier than cycle 40. Under `b`,
  no earlier than 39.
- So `L(1990 = a or c) >= 44` and `L(1990 = b) >= 43`.
- With `U = 43`, `U < L` excludes `a` and `c` at site 1990, keeping every tie. Site 1990 is forced
  to `b`.

In the terms of the first section, `Q_le(R, 43)` is UNSAT for the excluded plans: no plan with `a`
or `c` at 1990 has a schedule of cost `<= 43`.

**Reduction (MEASURED).**

| Quantity | Full model | Reduced model |
|---|---:|---:|
| Encoding assignments | 81 | 27 |
| Pre-presolve variables | 380 | 339 |
| Constraints | 964 | 829 |
| Encoding literals | 12 | 9 |
| Optional intervals | 110 | 85 |
| Optimum | 43 | 43 |

**Completeness (MEASURED).**

- Each of the 27 tied-optimal *encoding* plans was known independently.
- Each produced a validated 43-cycle placement in the reduced model.
- At `U = 44` the proof correctly removes nothing: `L = 44` is not above `U`. This is reported by
  the coordinator; the reproduction command does not print it.

**Scope.**

- "All 27 optimal encoding plans are discoverable" is not the same as enumerating every physical
  placement (issue cycles and scratch addresses) of each plan. Placements are Stage 2's search
  space, recovered up to regeneration (first section, "Many-to-one projections").
- It is not a full-kernel result. It is one 4-site slice.
- **Global bound transfer.** On a full kernel, a local cutoff must follow from the full objective
  cutoff plus a proved bound on downstream work. A locally observed timing cannot justify a global
  exclusion (section 11.2, R3; uncertainty note, example 2).

#### Example 2: adv_flow4, a bound on counts only

This is the contrast to example 1. Example 1's bound pins a *site* (`1990 = b`). Example 2's bound
proves *counts* only and leaves site identity to Stage 2. This is the quota use case of the first
section ("Count intervals for Stage 2").

Source: local reproducibility commit `3e0c6b5c`, branch `study/joint-count-bounds`, the same
command as example 1.

**Instance.**

- adv_flow4 as defined. It is a known mis-cut, pinned test instance: its 902 background slice leaves
  out part of the 902 placement. **No whole-kernel claim is made.**
- Witnessed local cutoff `U = 68`, inclusive, so ties are kept.

**The certified Stage 1 bound (mechanism (b), count intervals).** It is lane 2's Stage 1 OBBT cohort
relaxation (local-only branch `research/ppd-l2`, commit `e33cf882`, merged into the study branch as `dc6bfe36`).

- Over all schedules of cost `<= 68`, it proves the counts `a = 0`, `b = 2`, `c = 2` of the 4 sites.
- Both endpoints of each count interval coincide, so each count is proved exactly.
- It pins no site. Stage 2 decides which two sites take `b` and which two take `c`.

**Reduction (MEASURED).**

| Quantity | Full model | Reduced model |
|---|---:|---:|
| Encoding assignments | 81 | 6 |
| Pre-presolve variables | 380 | 283 |
| Constraints | 1,245 | 951 |
| Encoding literals | 12 | 8 |
| Optional intervals | 110 | 68 |
| Optimum | 68 | 68 |

**Completeness (MEASURED).** All 6 independent oracle optima were forced through the reduced
builder. Each produced a validated 68-cycle placement.

**Scope.** The same rules as example 1 apply:

- encoding plans, not every physical placement;
- one slice, and here a mis-cut, pinned one;
- the global bound-transfer requirement.

### 11.6 The 897 kernel in these terms (EMPIRICAL)

This complements the uncertainty framing of PR #134 and does not repeat it.

- **The witness.** The 897 kernel itself, its 81-row enumeration and its replay are in
  [897-witness/README.md](897-witness/README.md).
- **The other rows.** P1, all-`b` and the engine-slot columns are simulator replays decoded by
  ov-e-address. They come from local-only experiment branches: the l5 enumeration on
  `pilot/l5-experiment` at `7d9af967`, and the e-address pilot on `pilot/e-address`.
- **The code.** The address-carry proposal code is on `main` (commit `8abd0443`).

Every cycle count here is the shaped greedy's, simulated. None is a proved optimum.

**Two-sided bounds for the witness's family (from the witness README).**

- `U = 897`. This is the witnessed whole-kernel upper bound, and every family containing this
  completion inherits it.
- `L = 891` is a lower bound for rescheduling that keeps the saved engine counts and both
  standalone pause bundles exclusive. It comes from the 5,332 VALU ops on 6 slots, plus the pauses.
  The pooled arithmetic accounting gives `L = 890`.
- So that family's best cost is between 891 and 897, inclusive.
- Neither lower bound applies to other emissions. Neither is a global lower bound. A family whose
  lower bound is 897 can still tie (first section, "Two-sided bounds").

**OBSERVATION (simulated).** Columns: simulator cycles; ALU, VALU, LOAD, STORE and FLOW slots;
arithmetic equivalents; peak live scratch words; FLOW issued before bundle 650.

| Kernel (groups 0-3, rest `b`) | Simulator cycles | ALU | VALU | LOAD | STORE | FLOW | Arithmetic | Peak | FLOW < 650 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `aabb` | 897 | 10,614 | 5,332 | 1,684 | 1,087 | 848 | 6,658.75 | 1,533 | 644 |
| `cabb` | 898 | 10,630 | 5,330 | 1,684 | 1,087 | 847 | 6,658.75 | 1,525 | 643 |
| `abab` | 897 | 10,598 | 5,334 | 1,684 | 1,087 | 848 | 6,658.75 | 1,533 | 644 |
| P1 (`cbcc`, then `c`/`b`) | 898 | 10,622 | 5,333 | 1,684 | 1,087 | 840 | 6,660.75 | 1,477 | 628 |
| all-`b` | 898 | 10,606 | 5,330 | 1,684 | 1,087 | 850 | 6,655.75 | 1,485 | 640 |
| 902 | 902 | 10,646 | 5,360 | 1,684 | 1,087 | 814 | 6,690.75 | 1,485 | 613 |

The 81-build enumeration of section 11.3 gave 897 twice (`aabb`, `abab`), 898 77 times and 899
twice.

**1. Cycles against peak scratch: a two-point front.** The front is `(897, 1,533)` against
`(898, 1,461)`: the lowest-peak 898 in the enumeration (section 11.3), or 1,477 for P1. Neither point
dominates the other. The faster kernel is 3 words below the 1,536-word budget.

**2. Arithmetic against FLOW: non-dominated but unsupported.** The 897 is all-`b` with two early
`b` to `a` switches. That gives FLOW −2, arithmetic +3, and the broadcast of 3 back.

- Among the five kernels, none dominates `aabb` in (arithmetic, FLOW):
  - all-`b` has less arithmetic but more FLOW (850);
  - P1 has less FLOW but more arithmetic.
- It is **unsupported**. On the segment from all-`b` `(6,655.75, 850)` to P1 `(6,660.75, 840)`, the
  FLOW at arithmetic 6,658.75 is 844, and `aabb` has 848.
- So any weighted sum of these two counts ranks `aabb` behind all-`b` or P1 (THEOREM, section 6.1).
  An exact epsilon-constraint front keeps it.
- A count-only Stage 1 that selects by a single weighted score would not hand the 897 to Stage 2.
  A FLOW-only score ranks it above all-`b` but behind P1. Any positive weighting ranks it behind
  one of the two.
- Its advantage is an interaction in the greedy schedule that the counts do not show: two early
  `b` to `a` switches, at cycles around 26 to 70 (point 3).

**3. Totals and time move in opposite directions.** Against all-`b`, `aabb` issues 2 fewer FLOW in
total but 4 more before bundle 650.

- FLOW is saturated (67 of 67) in SSA cycles `[11, 78)` in every kernel. Relative to the micro
  base, `aabb` needs 6 more FLOW in that window.
- FLOW slack exists only after about bundle 650.
- The aggregate FLOW count therefore points the wrong way for the window that matters. This is the
  time-profiled demand `u_e(p, t)` of section 3, and the timing coordinate of witness (b).

**4. A measured non-dominated trade-off; reversal candidates only against `cabb` and `cbab`.** The (cycles,
peak) front comes from the 81 rows in [897-witness/residual.csv](897-witness/residual.csv). P1's
`(898, 1,477)` is a separate pairwise comparison, not one of the 81.

- **Not dominated.** In (arithmetic, FLOW, peak scratch):
  - P1 is `(6,660.75, 840, 1,477)`: 2 more arithmetic than the 897, but less FLOW and scratch;
  - all-`b` is `(6,655.75, 850, 1,485)`: less arithmetic and scratch, but more FLOW;
  - the 897 is `(6,658.75, 848, 1,533)`.

  Each pair is a trade, so neither 898 dominates the 897. A trade-off is not a reversal in the
  section 9 sense, which needs a *dominating* Stage 1 vector that loses after exact Stage 2.
- **Against `cabb` and `cbab`.** These are the only dominating comparators.
  - **`cabb`, MEASURED** (table above). LOAD and STORE are the same as in every other kernel: the
    address choices never change loads or stores. The source is ov-e-address's
    local-only build: one build with the same harness as `aabb`, simulator-checked on both layouts
    with 2 seeds. It has the same arithmetic as the 897, FLOW −1 and peak −8,
    so it weakly dominates the 897 on (arithmetic, FLOW, peak). Yet it takes 898 simulator cycles
    against 897: the dominated point is the faster one.
  - **The engine split differs.** The catalog's per-site claim (`c` dominates `a` at group 0) and
    the whole-kernel totals agree on arithmetic and FLOW. But VALU is −2 and ALU +16, through the
    greedy's shift decisions. Count dominance, local or global, does not imply cycle dominance here.
  - **Use pooled arithmetic.** The per-engine split depends on the schedule. So, across kernels,
    compare pooled arithmetic (VALU + ALU / 8); a VALU-only bound holds only with the engine
    assignment fixed (as for L = 891).
  - **Consequence for pruning.** "`c` dominates `a` at group 0", used as a prune, would have removed
    the 897's own choice. It is a count fact, not a cycle-preserving prune.
  - **`cbab`.** It stays DERIVED, about `(6,658.75, 847)`. Its row is in residual.csv (898 simulator
    cycles, 1,525 peak), but its engine totals were not decoded.
  - **Status.** Against these comparators the 897 rows are **reversal candidates**, labelled
    EMPIRICAL. Both sides are greedy cycles, not exact Stage 2 optima, so this does not meet section
    9's definition of a reversal, and it does not prove that any restriction loses a global optimum.
  - P1 and all-`b` are trade-offs, not reversal candidates.

**5. Two-sided bounds: site granularity binds, cohort granularity is vacuous.**

- **Site granularity.** On iso4 at `U = 43`, lane 2's site-granularity load row forces site 1990 to
  `b` (section 11.5, example 1).
- **Cohort granularity.** The same row at cohort granularity is vacuous. Its coefficient is the
  minimum over the cohort's members, so it is only as strong as the weakest member (local-only
  `research/ppd-l2`, `e33cf882`).
- **dense32w.** A cohort OBBT at `U = 718` proves only `[0, 30]`, which excludes nothing
  (local-only `probe/dense32-witness`, `88fc0d5e`).
- **The lesson for the 897.** Its distinguishing choices are *which* early sites take `a`, where
  FLOW is saturated. That is site- and time-specific information. A cohort count interval cannot
  express it, and a site-level lower bound has to see the saturated window to bind.

### 11.7 What changed in this note as a result

- **Section 1.** H targets the value within a tolerance. All-optima is the first section's exact
  criterion, reached by mechanisms (b) and (c), not by dominance alone.
- **Section 3.**
  - Family bounds `> U`, strict non-optimality proofs and exact expansion are sound exclusions
    besides substitution (R3, R2).
  - "Essentially never holds" is softened to an untested expectation.
- **Section 8.** Split-against-monolith ratios are quoted only with their scope.
- **Section 4.** The composition theorem needs no cross-site rows. It does not apply to section
  10's Z3 model (R1).
- **Section 6.2.**
  - `dominated` boxes use strict dominance and keep tie classes (R1).
  - Rule 3 uses `floor > U`, so ties are kept (R3).
- **Sections 7 and 10.** Keep every choice per vector, or one per proved automorphism class (R1,
  R2).

Not changed: R1 observes that section 9's three premises (complete coordinates, scope,
monotonicity) collapse into one property, weak monotonicity of cycles in the coordinates in that
context. The section 9 theorem remains correct as stated. Read its three premises as causes of that
one failure.

## 12. Open questions

1. Can the converse of the substitution theorem (section 3) be proved for contexts made of legal
   ops of this ISA, including 8-word alignment and memory ordering?
2. Scratch is a joint coordinate: the 897 kernel's 1,533 words is a property of the whole program,
   not of any site. What per-site scratch envelope is both sound and tight enough to keep the
   897's choices? A private peak ignores overlap with neighbours; an occupancy-in-time profile is
   closer to condition 4 but much larger.
3. Would the epsilon front of H have contained the 897's choices (`aabb` plus 28 `b`,
   [897-witness](897-witness/README.md); l4-presolve's classification of the 897's SSA against the
   site catalog independently gives `a, a`, then `b` at the other 30 round-3 address sites)? Point 2 of section 11.6 suggests a weighted-sum front
   would not, and an epsilon-constraint front in (arithmetic, FLOW) would. That is the cheapest
   retrospective falsifier, and it needs only the files now in the repository.
4. Is the boundary latency matrix enough timing information, or do resource *windows* (demand by
   time bucket, as the README's macro model proposes) also need to be on the front?
5. Scratch epsilon. Upward 8-word bucketing is harmless here. The budget, 1,536, is a multiple of 8,
   so `ceil(x / 8) * 8 <= 1,536` exactly when `x <= 1,536`. For the 897,
   `ceil(1,533 / 8) * 8 = 1,536`, which fits.
   - **The real risk is the additive epsilon cover of section 2.4.** The 897's choice may be
     represented only by a front point up to 8 words worse: `1,533 + 8 = 1,541 > 1,536`. That point
     is infeasible, so the choice is dropped.
   - **A safety margin also drops it.** Requiring 4 or more words of headroom does (section 0).
   - How should a scratch epsilon be chosen near the budget, or should scratch be exact?
6. When are per-site fronts too local? If most of the gain comes from shared definitions between
   sites, the right unit is a region (README "Build a small catalog"), and the front should be
   computed per region.
