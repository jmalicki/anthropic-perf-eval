# Dominance pruning: proving once which choices the CP-SAT model never needs

This is the canonical document for one project rule. **Optimisation choices belong to CP-SAT. A
choice may be left out of the model only if it is dominated**, meaning some optimal solution never
needs it. The dominance should be proved **once, for a class of problems**, not rediscovered by
solving each instance.

What the document covers:

- why this pays (section 0);
- the levels at which such facts act (section 1);
- the definitions and the proof pattern (sections 2 and 3);
- a ledger of every pruning and restriction in the model and Stage 1 (section 4);
- a worked example whose first version was wrong (section 5);
- how binary dominance generalises to the Pareto fronts of the Stage 1 notes (section 6);
- open candidates, how to add a fact, and prior art (sections 7 to 9).

The machine-checked part is `verification/const_alt_dominance.py`, run by
`./scripts/test.sh proofs` (checks `CA1` to `CA4`). Code references are to `origin/main` at
d394a606 unless a branch or commit is named.

## Contents

0. [Why: patterns recur, so a proof once is preprocessing forever](#0-why-patterns-recur-so-a-proof-once-is-preprocessing-forever)
1. [Levels, by how often their cost is paid](#1-levels-by-how-often-their-cost-is-paid)
2. [Definitions](#2-definitions)
3. [The proof pattern](#3-the-proof-pattern)
4. [Ledger](#4-ledger)
5. [Worked example: the ConstChoice subset filter](#5-worked-example-the-constchoice-subset-filter)
6. [From dominance to Pareto fronts](#6-from-dominance-to-pareto-fronts)
7. [Open candidates](#7-open-candidates)
8. [How to add a dominance fact](#8-how-to-add-a-dominance-fact)
9. [Prior art, and what may be distinctive here](#9-prior-art-and-what-may-be-distinctive-here)

## 0. Why: patterns recur, so a proof once is preprocessing forever

A general solver must rediscover a dominance on every instance and every solve. CP-SAT does have
dominance reasoning. Its presolve detects variable dominance: X dominates Y if, from any feasible
solution, "X++ and Y--" stays feasible and is no worse (`ortools/sat/var_domination.h`, OR-Tools
9.15). That detection is syntactic, works over the linear constraints of one model, is paid for
on every solve, and cannot know what an op computes.

A compiler does not emit arbitrary models. It emits a small vocabulary of **encoding patterns**
that recur across kernels, not only in this benchmark:

- a constant materialised by load, by flow `add_imm`, or by one ALU op from other constants;
- a select on the flow engine (vselect) or on the vector ALU (multiply_add);
- a vector op, or 8 scalar lanes;
- a tree level read by gather, or by a select over cached nodes;
- identical groups of ops;
- alternative implementations of a fragment (alternative groups, draft #327).

A dominance proved once for a **pattern class** becomes **preprocessing**. The dominated
alternative is never offered, so no solve pays for it. The proof is paid once at development
time, and it holds for every kernel whose instances meet the class's conditions.

**Positioning against CP-SAT.** Each fact here could in principle be a presolve rule inside the
solver. We encode them on our side because they depend on semantics the solver never sees:

- what an op computes (two derivations produce the same constant);
- the liveness rules of our scratch model and of address assignment;
- our lowering (which register an `AluDerive` reads, the reserved zero word);
- which alternatives exist before the model is built.

At the compiler level they are far easier to state and prove than to generalise and send
upstream. **These are domain-specific presolve rules with proofs, applied ahead of the general
solver.** This is not a claim that CP-SAT could not do them; they complement its presolve rather
than replace it.

## 1. Levels, by how often their cost is paid

The same proof machinery can act at several points in the pipeline, ordered by how often the
cost is paid:

| Level | Paid | What happens | Status |
|---|---|---|---|
| **1. Class proofs** | Once, at development time | Z3 proves dominance, symmetry, rewrite identities and bound soundness for a class (`verification/`) | In use |
| **2. Pattern libraries** | Once per encoding pattern, reused across kernels | Alternative generation per pattern, each with its pruned alternative set or its Pareto front of COUNTED cost vectors (section 6). Candidate generators: equality saturation, tree DP | **Proposed** as a level. Today generation lives in the emitter (`compute_const_*`, `emit_*`) and in the alternative groups (#327) |
| **3. Instance preprocessing** | Every build, polynomial | Apply level-1 rules: drop dominated alternatives, detect symmetry (`group_symmetry.rs`), tighten domains (ASAP/ALAP, `resource_bounds.rs`), capacity floor, LP-style bounds | In use |
| **4. Coarse solve** | Every plan search | Stage 1: encoding per group and round over op counts (`scripts/research/stage1_features.py`, `scripts/emission_structure.py`) | **Proposed** as a level in this frame. The tools exist |
| **5. Final CP-SAT schedule** | Every build | The full model, with staged solves as sub-levels (no-scratch then repair, windows). A stage may fix an earlier stage's decision only if that is proved D; otherwise the fix is an H restriction (section 2) | In use |
| **6. Check and learn** | Every result | Dataflow proof (`verification/kernel_dataflow.py`), validation, strict upstream. Ladder feedback: a class A miss (missing choice) goes to level 2; a class B miss (missing row or dominance) goes to levels 1 and 3 | **Proposed** as a level. The checks exist; the routing is practice, not code |

**Cross-cutting: bounds.** A lower bound from any level prunes everything that cannot beat it.
A validated schedule is the upper bound. When a family's lower bound exceeds the incumbent, the
family is excluded and every optimum is kept (section 6.1). Each ledger row (section 4) names
the level it acts at.

## 2. Definitions

**Model.** `M` is the CP-SAT model of one emitted SSA program (`scheduler_rs/src/cpsat_scheduler/`).
Its solutions are schedules `S`. A schedule fixes an issue cycle for every op, the encoding
literals (ConstChoice, SelectChoice, VALU shift, vbroadcast elimination) and the lane cycles,
and satisfies every row. Its objective is `f(S)`: the makespan, plus the tie-breaker by default.

**Restriction.** Anything that makes the feasible set smaller: an alternative left out, a domain
narrowed, an ordering row added, a literal fixed. `M ∧ R` is the restricted model.

**Dominated restriction** (label **D**). `R` is dominated if `min f(M ∧ R) = min f(M)`, that is,
some optimal schedule of `M` satisfies `R`. A dominance argument proves this with a map
`φ : feasible(M) → feasible(M ∧ R)` such that `f(φ(S)) <= f(S)`. `φ` is the schedule
transformation: an exchange, a swap or a sort. It must be total, defined on every feasible
schedule and not only on the optimal ones a solver happens to return.

**Dominated alternative.** Alternative X of a choice is dominated by alternative Y when "use Y
instead of X, change nothing else" is such a `φ`. Removing X is then D, provided a dominating
alternative stays in the model (CA2, section 5). This is the per-op case of the **placement-wise
substitution theorem** of the Stage 1 notes (stage1_pareto_frontiers.md section 3). For every
local placement of X there is a placement of Y that, in every cycle:

- uses no more slots;
- reads its inputs no earlier;
- keeps its inputs live no longer;
- makes its output visible no later;
- occupies no more words.

**Heuristic restriction** (label **H**). Any restriction without a dominance argument. Under an H
restriction, CP-SAT's "OPTIMAL" means optimal for the restricted model, never for the problem.
Every result names the H restrictions in force. They are debts, each to be removed or proved D.

**Class.** The set of instances a proof quantifies over. It states its parameters (numbers of
ops, groups, constants and rounds; operand values; producer maps; cycles) and the rows it
assumes the model has. The ledger statuses (section 4) correspond to the labels of the Stage 1
notes:

| Ledger status | Evidence | Stage 1 note label |
|---|---|---|
| PROVED-CLASS | Z3: no instance of the stated class violates the claim. Free symbols are unbounded integers or uninterpreted functions, never sampled | THEOREM, or SCOPED GUARANTEE when the class is a stated scope |
| CHECKED-INSTANCE | Holds on the instances built, possibly many random graphs. Still a test | OBSERVATION |
| LEMMAS-PROVED-CLASS, COMPOSITION-ARGUED | Every local lemma (one edge, one op, one cycle count) is PROVED-CLASS with all sizes symbolic; the step that composes them over a whole graph (induction over a topological order, a sum over cycles) is a written argument, not a Z3 query. Weaker than PROVED-CLASS only by that written step | THEOREM with the composition named as argued |
| ARGUED | A prose exchange argument. Unchecked, and can be wrong (section 5) | CONJECTURE until checked |
| HEURISTIC | No argument: a debt | — |
| UNSOUND-REMOVED | Shown to cut an optimum; removed or kept out | Refuted claim, with its counterexample |

**Role of Z3** (user, 2026-12-01). Z3 is not a stronger solver than CP-SAT and does not solve
instances. It proves dominance for a whole class once, so the pruning applies without
re-solving. A Z3 run on one instance is a test.

**Superset rule** (user, 2026-12-01). A feature that only *adds* alternatives gives a model whose
feasible set contains the old one, so its optimum is no worse. If CP-SAT does worse with it, one
of three things happened:

- (a) a solve did not reach OPTIMAL;
- (b) the model is not a superset;
- (c) there is a bug.

Dominance pruning is the one admissible way to shrink a model without losing this guarantee.
The pruned model is not a superset, but its optimum equals the unpruned one. The superset test
still applies: fix the control's solution in the feature model. If it is infeasible only because
of pruning, that pruning must be D.

**One optimum, not all; compatibility.** A dominance keeps one optimum. Ties can be cut, and
that is all CP-SAT needs. Two D rules can each keep an optimum while their conjunction keeps
none. Combining them needs one map `φ` serving both, or maps that commute (Chu and Stuckey's
compatibility). Keeping *every* optimum is the stronger `Q_le` criterion (section 6.1).

## 3. The proof pattern

A dominance proof is an exchange argument written as a schedule transformation `φ`, in three
steps:

1. Say what `φ` changes (an encoding literal, cycles, a permutation of groups) and what it keeps.
2. Show `φ(S)` is feasible for every constraint family below, for every feasible `S`.
3. Show `f(φ(S)) <= f(S)` for both the makespan and the tie-breaker. A proof for the makespan
   alone holds only under `--cpsat-objective makespan` and must say so.

To compose, prove one application of `φ` from **any** feasible schedule; induction then covers
any number of applications. `LANE-sort-dag` (one compare-exchange step) and `CA1` (one swap)
work this way.

### Checklist of constraint families

These are the rows of `model.rs` and `op_times.rs`. For each family a proof says one of three
things: `φ` preserves it; it cannot be affected, and why; or it is not covered, in which case
the claim is conditional on it.

| # | Family | Where | What typically breaks |
|---|---|---|---|
| 1 | Slots per engine (ALU 12, VALU 6, Load 2, Store 2, Flow 1); optional intervals per encoding | model.rs section 8 | Alternatives that move work between engines; a split shift's two cycles |
| 2 | Precedence with **encoding-dependent latency** (`visible`, `last_read_end`; the multiply-add select path takes 2 cycles, vselect 1) | op_times.rs, model.rs section 5 | Sorting or exchanging ops whose latency depends on their encoding |
| 3 | Conditional precedences of alternatives (`const_choice_prec_*`, select paths, readers of eliminated vbroadcasts) | model.rs section 6 | An alternative that waits on producers the other does not |
| 4 | **Enabledness** of an alternative: switched off when an operand has no producer (reserved zero word, earlier section) | model.rs:1519-1561 | Removing X for a Y that is off when X is on (section 5) |
| 5 | Memory edges (`SsaOp::mem_deps`: RAW 1, WAR 0, WAW 1) | memory_deps.rs | Reordering loads and stores. Empty in today's kernels; a proof must say so |
| 6 | **Scratch liveness**: the CP-SAT cumulative (`[def, last_read)`, phase timeline) and address assignment's rule (AluDerive operand extension, the multiply-add hold) | model.rs section 8, address_assign.rs | Any change of reader set or read cycle. Shobaki et al.: 50.2 % of makespan-safe dominance edges were pressure-safe |
| 7 | **Lanes of shifted ops** (per-lane cycles, completion, lane-wise precedence) | model.rs section 6, `verification/lane_model.py` | Sorting when lanes wait lane by lane (LANE-sort-lane-specific-producers) |
| 8 | Domains: ASAP/ALAP, the greedy cap, the horizon, resource-aware bounds, the makespan domain | bounds.rs, resource_bounds.rs | `φ(S)` leaves a tightened domain. This is safe only when every tightening is proved for the pruned model |
| 9 | Other rows: symmetry, makespan rows, window pins, section live-ins and live-outs | model.rs, makespan_rows.rs, window.rs | Composition with another restriction (compatibility) |
| 10 | Objective: makespan and the tie-breaker (sum of completion cycles) | model.rs section 10 | Moving an op later at the same makespan is valid only for `--cpsat-objective makespan` |

## 4. Ledger

Each row has exactly one **Status**: PROVED-CLASS, LEMMAS-PROVED-CLASS (composition argued),
CHECKED-INSTANCE, ARGUED, HEURISTIC or UNSOUND-REMOVED (section 2). The other columns:

- **Level**: where the restriction acts (section 1).
- **Scope**: **kernel-specific**, **instance**, or **pattern-class**. A pattern-class row also
  gives the reuse condition: what another kernel must satisfy to reuse the fact.
- **Default**: whether it is in force in a default build.

| # | Restriction | Level | Where | Removes | Scope (reuse condition) | Default | Status | Evidence |
|---|---|---|---|---|---|---|---|---|
| 1 | Sorted lanes (`--cpsat-lane-model sorted`) | 5 | model.rs section 6, `CpsatLaneModel` | 8! lane permutations per shiftable op | Pattern: any vector op run as scalar lanes, with no row tying lane i to a lane-specific producer | off | PROVED-CLASS | Per row shape: `LANE-sort-dag`, `LANE-network-sorts`. Composition over the whole model is argued (one row shape at a time) and backed by a structural test, tests/test_cpsat_lane_model.py, which checks that every lane row of real exported models has a proved shape; docs/CPSAT_LANE_MODEL.md |
| 2 | Pinned lanes of unshifted ops | 5 | same | Free lanes of unshifted ops | Pattern: same | off | PROVED-CLASS | `LANE-pin-dag`, `LANE-pin-unconditional-precedence`; composition as row 1 |
| 3 | Sorted and pinned | 5 | same | Both | Pattern: same | off | PROVED-CLASS | `LANE-sorted-pinned-dag`; composition as row 1 |
| 4 | Checked group symmetry: one anchor per identical group, in a chain | 3 (detect), 5 (rows) | cpsat_scheduler/group_symmetry.rs | Group permutations | Pattern: groups isomorphic including encodings and latencies (checked mechanically per instance) | off | ARGUED | The sorting argument is Z3-proved for every orbit size, given premise P: `GSC1-conjugation`, `GSC2-lex-descent`, `GSC3-orbits-independent` in verification/group_symmetry_class.py. P says that each pair the check accepts gives a swap that is an automorphism of the model, and it is a code audit (table in that file), so the row stays ARGUED. P was false before the fix: `GSC-keep-live-reader` has an instance the check accepted where the chain raises the optimum from 3 to 4. The reason is that keep_live and delta reads by an op outside the groups were not compared. The fix compares every scratch reader with its role. Tests: `GS1-anchor-chain` (random instances, no scratch) |
| 5 | Declared symmetry rows `sym_ord_*`, `sym_lex_*` | 5 | model.rs:1109, 1178 | Orders inside ordering groups; one anchor per round | Kernel-specific (emission-declared groups) | **on** | HEURISTIC | BUGS.md "Emission-declared symmetry rows are not justified"; `GS2`, `GS3` (SAT) |
| 6 | Symmetry-aware ASAP tightening from the declared ordering | 3 | bounds.rs:1015 | Early cycles | Kernel-specific; inherits row 5 | **on** | HEURISTIC | CLAUDE.md `--asap-alap-tightening` |
| 7 | Resource-aware issue-cycle bounds (`energetic`) | 3 | resource_bounds.rs | Early and late cycles | Pattern: unit-task DAGs with these op kinds. Constants count no slot, which covers ALU alternatives as a relaxation | **on** | LEMMAS-PROVED-CLASS, COMPOSITION-ARGUED | `RBC1`-`RBC8` in verification/resource_bounds_class.py: counting, rounding, joint capacity, `min_work`, the head step over one edge and one op, the tail step and descendant lanes, for every op kind, literal value and lane model, all sizes symbolic. Composition (induction over the topological order) argued in that file. Assumes A1-A7 there (the edge rows of model.rs sections 5-5d, every slot in its cumulative, so not window probes, domains in `[0, horizon - 1]`, no shiftable vbroadcast, now a `debug_assert!`). Guards (SAT): `RBC5-shiftable-vbroadcast`, `RBC8-shiftable-source`. Tests: `RB1`-`RB3` (random and crafted graphs) |
| 8 | Makespan rows (`static`, `bucketed`) | 3 | makespan_rows.rs | Makespans below head/tail bounds | Pattern: same | off | LEMMAS-PROVED-CLASS, COMPOSITION-ARGUED | `MRC1`-`MRC6` in verification/makespan_rows_class.py, with all sizes symbolic and every literal value: head and tail steps over one edge of any kind (data, memory, eliminable vbroadcast, either select path, shifted or not, both lane models), the cycle count, both work tables against the occupied units, including joint VALU+ALU capacity, `makespan_ge_prefix_end`, and `suffix_start`. The composition (induction over the topological order, sums over windows) is argued in that file. Assumes A1-A5 there: the edge rows, `max_cycle` over `c`, completion and `fma`, every counted interval in its cumulative (so not window probes), and the classes passed. Guard (SAT): `MRC5-fma-without-early`. Tests: `MR1`-`MR3` |
| 9 | Old per-group counting rule | 3 | removed | Earliest cycles raised by counting | (counterexample) | removed | UNSOUND-REMOVED | `RB-old-counting-rule` (SAT); docs/ENERGETIC_REASONING_FOR_UNIT_TASKS.md |
| 10 | R_precedence_demand | 3 | never shipped | Demand-window exclusions | (counterexample: 3-op chain) | removed | UNSOUND-REMOVED | docs/ASAP_ALAP_SLOT_TIGHTENING.md |
| 11 | T7 slot tightening | 3 | replaced | Slot exclusions | (counterexample, 2r/16b: 368 against 36) | removed | UNSOUND-REMOVED | docs/SLOT_TIGHTENING_T7_COUNTEREXAMPLE.md; `T7-*` |
| 12 | Greedy ALAP cap: greedy cycle + 15 | 3 | model.rs:668 | Later cycles | Instance (depends on the greedy) | **on** | HEURISTIC | config.rs:348 |
| 13 | Horizon: greedy + 20, raised to the max-latency path and to the op count | 3 | config.rs:349-361 | Longer schedules | Pattern, argued: with the raises an optimum fits | **on** | ARGUED | CLAUDE.md `--cpsat-horizon-*`. Without the raises: HEURISTIC |
| 14 | Capacity floor as the lower end of the `makespan` domain; N-way ConstChoices count as neither Load nor Flow (#297) | 3 | bounds.rs:419; model.rs (called with `load_count - n_nway`) | Makespans below the floor | Pattern: any op mix with binary and N-way ConstChoices | **on** | PROVED-CLASS | `T14-capacity-floor-nway`, `T15-load-row-nway` (verification/theorems.py); regression instance `CA4-capacity-floor-instance` (UNSAT). Before #297 the floor counted every ConstChoice on Load or Flow and cut a 2-cycle optimum (floor 3) |
| 15 | ConstChoice ALU alternatives capped at 2 per constant (`take(2)`) and depth 4 (values up to 15) | 2 | types.rs:812, emit_ssa.rs:787 | Every other one-op derivation | Pattern (constant derivations) | **on** | HEURISTIC | WORKER_RULES "Only dominated options may be removed"; replaced by row 16 on its branch |
| 16 | ConstChoice subset filter: remove X if another alternative reads a subset of X's operand values, **zero included** | 2 | feat/const-alt-dominance (tip f90798a7; the fix is fb825495). Unmerged, never compiled, no PR | Dominated derivations | Pattern: any choice whose alternatives are single ops with the same engine, slot count and latency, reading registers whose producers are named per value, with enabledness antitone in the operand set | branch (unmerged) | PROVED-CLASS | `CA1-subset-swap`, `CA2-filter-order`. The class proof covers the filter **as specified here**. It does not check the Rust code, which is uncompiled; its tests, including `alu_alternatives_are_exact_and_undominated`, have never run |
| 17 | The same filter as first written (214ffb55: 0 dropped from operand sets) | 2 | 214ffb55 on feat/const-alt-dominance | Also alternatives "dominated" by a switched-off or later-waiting zero reader | (counterexample) | fixed on the branch | UNSOUND-REMOVED | `CA1-zero-excluded` (SAT); `CA3-instance-optimum` (optimum 2 to 3) |
| 18 | ALU alternatives reading the reserved zero word switched off | 5 | model.rs:1519-1545 | Sub{0, b} and the like | Pattern (a model limitation) | **on** | HEURISTIC | model.rs comment |
| 19 | Section solves switch off alternatives with an operand from an earlier section | 5 | model.rs:1519-1561 | Cross-section derivations | Pattern | in repair | HEURISTIC | model.rs comment |
| 20 | DCE drops ConstChoice alternatives naming a removed constant | 3 | emit_ssa.rs:1382 | Derivations from dead constants | Pattern. Argument: produce v with c's encoding in c's slot; v is visible earlier and no more words are live, since c's word is gone | **on** | ARGUED | BUGS.md (fixed DCE entry) |
| 21 | Fixed emission (flags, `--emission-plan`) chosen before CP-SAT | 4 | generate_ssa_kernel.py, Stage 1 | Every other encoding, rewrite and plan | Kernel-specific | **on** | HEURISTIC | WORKER_RULES "Options are for ablation" |
| 22 | Per-section feasibility solves | 5 | tick_tock_ssa/mod.rs | Cross-section moves | Instance | when over budget | HEURISTIC | CLAUDE.md "Three-phase" |
| 23 | Window probe pins everything outside the window | 5 | window.rs | Moves outside the window | Instance (analysis) | off | HEURISTIC | docs/WINDOW_OPTIMALITY_PROBE.md |
| 24 | `--scratch-model pools` | 5 | model.rs scratch | Schedules that fit in words but not in pools | Pattern (a sufficient condition) | off | HEURISTIC | docs/ALLOCATION_CONJECTURES.md |
| 25 | `--cpsat-scratch-time cycle` | 5 | model.rs scratch | Schedules relying on same-cycle reuse | Pattern (overcounts by 46 to 80 words) | off | HEURISTIC | `scripts/scratch_time_overcount.py` |
| 26 | Stage 1: record d3/d5 literals fixed off | 4 | stage1_features.py:94-95 | Record encodings | Kernel-specific | Stage 1 | HEURISTIC | `RESTRICTIONS` |
| 27 | Stage 1: grandchild banks fixed on | 4 | stage1_features.py:96 | Bank-off plans | Kernel-specific | Stage 1 | HEURISTIC | same |
| 28 | Stage 1: CHAIN all or nothing, graded memory contract only | 4 | stage1_features.py:97 | Partial chains | Kernel-specific | Stage 1 | HEURISTIC | same |
| 29 | Stage 1: offers assumed additive | 4 | stage1_features.py:101 | Interaction terms | Pattern (aggregate composition) | Stage 1 | HEURISTIC | general_decomposition_method.md C3 (REFUTED in general) |
| 30 | Stage 1: record exclusions (placeholders) | 4 | stage1_features.py:102 | Overlap sites, banks | Kernel-specific | inert | HEURISTIC | same |
| 31 | Alternative groups H-shift: no shift inside a group implementation | 2/5 | draft #327 | Shifted implementations | Pattern | branch | HEURISTIC | #327; alternative_groups.md |
| 32 | H-sym: checked symmetry ignores groups | 5 | draft #327 | Symmetry over offering ops | Pattern | branch | HEURISTIC | same |
| 33 | H-window: window and section solves offer no groups | 5 | draft #327 | Group choices in windows | Pattern | branch | HEURISTIC | same |
| 34 | H-choice: ConstChoice and SelectChoice never in a group | 2 | draft #327 | Mixed groups | Pattern | branch | HEURISTIC | same |
| 35 | H1 (#276): at most two new header-lane derivations per constant | 2 | #276 | Further derivations | Kernel-specific (header lanes) | branch | HEURISTIC | alternative_groups.md |
| 36 | H5: bidirectional shift only for true lane maps | 2 | alternative groups | Other maps | Pattern | branch | HEURISTIC | same |

**Counts by status** (36 rows):

| Status | Rows | Count |
|---|---|---|
| PROVED-CLASS | 1, 2, 3, 14, 16 | 5 |
| LEMMAS-PROVED-CLASS, COMPOSITION-ARGUED | 7, 8 | 2 |
| ARGUED | 4, 13, 20 | 3 |
| HEURISTIC | 5, 6, 12, 15, 18, 19, 21-36 | 22 |
| UNSOUND-REMOVED | 9, 10, 11, 17 | 4 |

**Counts by scope:**

- pattern-class: 25 rows (1-4, 7-11, 13-20, 24, 25, 29, 31-34, 36);
- kernel-specific: 8 rows (5, 6, 21, 26-28, 30, 35);
- instance: 3 rows (12, 22, 23).

Most of the debt is pattern-class, so a proof would be reused by every kernel that meets the
row's reuse condition.

**In force in a default build:**

- HEURISTIC rows 5, 6, 12, 15 and 18. A default CP-SAT "OPTIMAL" is optimal for the model
  restricted by all five.
- Rows 7 and 13, which have only instance or prose support.

**Not restrictions, so not in the ledger:**

- the emission rewrites R8 and later (`verification/rewrites.py`), which are equivalences;
- the phase scratch timeline (A8, `verification/allocation_conjectures.py`), which is about
  model fidelity.

## 5. Worked example: the ConstChoice subset filter

### 5.1 The claim

A ConstChoice op `C` materialises one constant value. Its alternatives are:

- Load;
- AddImm (flow);
- a one-op ALU derivation: `Add{a,b}`, `Sub{a,b}`, `Mul{a,b}` or `Shift{base,s}`.

Each derivation is one scalar ALU op reading two constant registers. The shift amount is also a
register (`ConstEncoding::dependencies`, types.rs:492).

Commit 214ffb55 (branch `feat/const-alt-dominance`; unmerged, uncompiled, no PR) replaces the two caps of row 15. It offers
every one-op derivation, then removes X when another alternative Y reads either a strict subset
of X's operand values, or an equal set and comes earlier in the list. Its argument is a doc
comment, uncompiled and unchecked:

> Y waits on a subset of X's producers and extends the lifetime of a subset of the values X
> reads, at the same cycle, on the same engine; so any schedule using X stays feasible, with
> the same makespan and no more scratch, using Y.

The operand set there was `const_alu_operand_set`, which **dropped 0** ("the reserved zero word:
no producer, never freed").

### 5.2 Family by family

`φ` keeps every op at its cycle and switches `C` from X to Y at its cycle `t`.

| Family | Holds? | Why |
|---|---|---|
| 1 Slots | yes | Both are one ALU interval of size 1 at `t` (model.rs section 6b) |
| 2 Latency | yes | Every encoding is issued at `t` and visible at `t + 1`, so consumers and the makespan cannot tell them apart |
| 3 Conditional precedence | **only with every operand in the set** | `const_choice_prec_*`: chosen ⇒ `t >= visible(producer(v))`. When 0 has a producer (`emit_const_choice(0)`, emit_ssa.rs:2165), Sub{0,b} waits on it and X may not |
| 4 Enabledness | **only with every operand in the set** | model.rs:1519-1561 switches an alternative off unless both operands have a producer. With the zero word reserved and unproduced, Sub{0,b} is always off. It still "dominates" X, so X is removed and no ALU alternative remains. Section solves switch off cross-section operands the same way |
| 5 Memory | n/a | ConstChoice has no memory location |
| 6 Scratch | yes, value by value | Address assignment extends each operand's word to at least `t + δ` (address_assign.rs:424; δ = 0 on the phase timeline, 1 on the cycle timeline). Fewer readers give an end no later for every value. The CP-SAT cumulative has no term for these reads (`scratch_readers_by_vreg` sees only `Operand::Imm`); that is a separate gap between model and allocator |
| 7 Lanes | n/a | ConstChoice is not shiftable |
| 8 Domains | yes | ConstChoice's ASAP/ALAP do not depend on the alternative list. Resource bounds count no slot for constants. The capacity floor counts N-way ConstChoices as neither Load nor Flow since #297 (row 14) |
| 9 Other rows | yes | `group_symmetry.rs` is checked on whatever model it is given. The window probe's hint falls back to Load when the reference used a removed X; that is a hint, not a row |
| 10 Objective | yes | Every cycle is unchanged |

Adversarial cases:

- **Different op kinds on one engine.** All are one ALU slot with latency 1. The tie-break keeps
  one alternative per equal set.
- **AluDerive lifetime extension.** Family 6.
- **Different last-use times.** Each end is `max(other readers, t + δ)`, compared per value.
- **The dominating operand is kept alive only by this use.** X reads it too, so X keeps it alive
  as well. A constant whose only "use" is an alternative is removed by DCE together with every
  alternative that names it (row 20).
- **Self-reference.** If Y reads `C`'s own value, so does X. The uninterpreted `vis` covers
  `vis(v) = t + 1`.
- **Transitivity.** Each removed alternative needs a dominator that is kept. CA2 shows the
  removal relation is a strict partial order, and a finite one has a minimal element below each
  element.
- **Ties and the zero word.** This is where the argument fails: families 3 and 4.

### 5.3 What Z3 says

| Check | Expected | Result | Meaning |
|---|---|---|---|
| `CA1-subset-swap` | UNSAT | UNSAT | **Class proof, with 0 in the set.** No feasible schedule that uses X becomes infeasible when it uses Y. The class covers unbounded integer operands (any sign, equal operands, zero); uninterpreted producer existence, visibility, definition and other-reader end (so whole-kernel and section solves both); any cycle, other ALU load, consumer and makespan; and both scratch timelines |
| `CA1-zero-excluded` | SAT | SAT | **Counterexample** to the filter as first written. The check requires X = Add and Y = Sub of the same value, so the witness is a real pair: X = Add{-1, 2}, Y = Sub{0, -1}. Y passes the subset test only because 0 is left out, and it is switched off (0 has no producer) while X is on. When 0 is produced, Y can instead wait on 0's producer |
| `CA2-filter-order` | UNSAT | UNSAT | **Class proof.** The removal relation is irreflexive and transitive for sets of any size (Z3 arrays) |
| `CA3-instance-optimum` | SAT | SAT | **Instance** (OBSERVATION). Value -3, available {0, 3, -6}, zero word reserved. The ported filter as first written keeps only Sub{0, 3}, which is switched off; corrected, it also keeps Add{-6, 3}. Next to three loads and one flow op, the optimum is 2 with Add{-6, 3} and 3 without it. All three facts are solver-checked: a 2-cycle schedule with it, none without it, and a 3-cycle schedule without it |
| `CA4-capacity-floor-instance` | UNSAT | UNSAT | **Regression instance** for row 14. The floor as called since #297 is 2, and no schedule is shorter. Before #297 the floor on the same instance was 3 |

Taken as given, not derived (also stated in the module docstring):

- the rows that name an ALU alternative are only those listed (read from model.rs; no test pins
  this);
- every ALU alternative is one ALU slot with latency 1;
- each alternative computes the value (an exact integer identity, tested in Rust on the branch).

### 5.4 Correction (landed on the branch)

The operand set is every value read, zero included: `enc.dependencies().into_iter().collect()`.
The proof needs exactly three properties of this set:

- enabledness is **antitone** in it: if Y is off, some operand of Y has no producer, that
  operand is also X's, so X is off too;
- precedence is monotone in it;
- scratch is monotone in it.

nwb-broadcasts applied the fix in fb825495 (branch tip f90798a7 cites CA1 and CA2), with a Rust
test that `alts(-3, {0, 3, -6})` keeps both Add{-6, 3} and Sub{0, 3}. The Rust code and tests
are unmerged and have never been compiled or run, so the class proof covers the filter as
specified, not yet any built implementation.

## 6. From dominance to Pareto fronts

This section connects the rule to three Stage 1 notes, keeping their labels (THEOREM, SCOPED
GUARANTEE, CONJECTURE, OBSERVATION):

- [stage1_pareto_frontiers.md](research/stage1_pareto_frontiers.md)
- [pareto_bound_sets.md](research/pareto_bound_sets.md)
- [macro_micro_uncertainty.md](research/macro_micro_uncertainty.md)

**Binary dominance is a front with one point.** "X is never needed" is the special case of a
Pareto front where only one point survives. Most alternatives trade off across coordinates:

- slots on the vector ALU, scalar ALU, load and flow engines;
- the latency from each input to each output;
- scratch words over time.

Two examples. A select on flow costs one flow slot and 1 cycle; on the vector ALU it costs vector
slots and 2 cycles. A vector op costs one VALU slot or eight ALU slots. Neither alternative
dominates in either case. The preprocessed object is then a **front**: the non-dominated cost
vectors per pattern, site or region, with the choice among them left to the solver.

### 6.1 The caution, carried over

These points are taken from stage1_pareto_frontiers.md sections 2, 3 and 11.1.

- **THEOREM** (section 2.1 there). Exact dominance in aggregate coordinates does not imply fewer
  simulator cycles in every context. Witness (b) there has `d(A) < d(B)` in every aggregate,
  and `B` is strictly better in one context. Aggregates forget *when* the demand falls.
- **Pareto-only exclusion, applied in every context, carries no general all-optima guarantee**
  (mechanism (a), section 11.1 there). It keeps the optimal value and one witness only where
  cycles are weakly monotone in the coordinates, or under the placement-wise substitution order
  (section 3 there). The ConstChoice filter is that second case: CA1 checks the substitution
  conditions cycle by cycle, not in aggregate.
- **THEOREM (all optima).** What certifies an exclusion that keeps *every* optimum is the query
  `Q_le(R, U)`. It asks whether some schedule outside the retained set `R` has at most `U`
  cycles, for a validated `U`. If `Q_le` is UNSAT, every optimum lies in `R`. When `U = OPT`
  the condition is exact. The strict query `Q_lt` keeps only the optimal value.
- **THEOREM (exclusion by two-sided bounds).** If `U(A) < L(B)`, excluding family `B` keeps every
  optimum. With equality, `B` must be kept, since it may hold tied optima. `L` comes from a
  proved relaxation, `U` from a validated completion inside `A`. Resource lower-bound sets
  exclude nothing about cycles until they are turned into a certified cycle floor. Each
  upper-bound vector must be attained by a single witness: witnesses at `(8,5)` and `(12,2)` do
  not certify `(8,2)`.

So this document's D label (a dominance proof that keeps one optimum) is mechanism (a), made
sound through substitution. `Q_le` and two-sided bounds are mechanism (b). Proved symmetry with
regeneration is mechanism (c). Their guarantees differ, so they are reported separately.

### 6.2 Levels at which fronts and bounds can feed the pipeline

| Level | Object handed on | What is proved | What is conjectured or missing |
|---|---|---|---|
| Per-op alternatives (levels 2 and 3) | The pruned alternative list of one choice | **THEOREM** for the ConstChoice filter (CA1, CA2): the substitution conditions hold per cycle for the class | SelectChoice and VALU shift: no alternative dominates, so the front is the full set and the solver chooses. Nothing is pruned there today, which is correct |
| Per-pattern and alternative-group fronts (level 2; draft #327) | Implementations of a fragment, each with a counted cost vector, offered as optional ops | Each implementation's equivalence (`verification/ssa_equivalence.py`). Removing one is **D only under placement-wise substitution**; otherwise every implementation stays | **CONJECTURE** (section 3 there): between structurally different fragments, substitution rarely holds, so exact context-free pruning removes almost nothing. Fronts must be scoped (to a context class or a pinned boundary) and carry their scope. Rows 31-34 are the current debts |
| Per-site and per-region fronts, from Stage 1 to Stage 2 (levels 4 to 5) | Per site: the interface, a certified envelope per coordinate including the input-to-output latency matrix, setup charges, a witness, and every choice per vector or a ledger box (section 7 there) | **SCOPED GUARANTEE**: if every entry's equivalence proof holds and Stage 2 validates the stitched kernel, the returned kernel is correct and its cycle count is an upper bound. **OBSERVATION**: certified bounds cut Stage 2 from 81 encoding plans to 27, and to 6, on two 4-site slices (section 11.5 there), with every optimal plan kept | **CONJECTURE** (section 6.3 there): whether compact per-site fronts suffice at whole-kernel scale. Composite fronts explode, so publish them per site or per small region |
| Bounds (cross-cutting) | `L(B) <= C*(B) <= U(B)` per family | **THEOREM**: two-sided exclusion, as above. The capacity floor (row 14) is a proved `L` for one emission | See the proposal below |

**Proposal: max-min and min-max bounds (nothing implements this).** Two quantities arise when a
fragment with alternatives is placed into a class of contexts `K` (pinned neighbours, a boundary
interface):

- **Robust upper bound: min over alternatives of max over contexts.**
  `U_robust(site) = min_a max_{ctx ∈ K} cost(a, ctx)`. It is the cost that the best single
  alternative, fixed in advance, guarantees against the worst context in `K`. Its use is fixing
  an alternative before Stage 2 when that fix must be safe in every context of `K`.
- **Optimistic lower bound: min over contexts and alternatives.**
  `L_site = min_ctx min_a cost(a, ctx)`. It is a relaxation-valid lower bound over everything
  Stage 2 could choose. Summing or taking the maximum per engine gives a family floor `L(B)`.

An exclusion still needs `U(A) < L(B)` (THEOREM above). Comparing `U_robust` of one alternative
with `L_site` of another is the context-independent form of that test. It succeeds only when the
worst context for one alternative still beats the best context for the other, which we expect to
be rare. It also needs certified `cost` endpoints (envelopes), not costs read off sampled
schedules.

## 7. Open candidates

| Candidate | Claim | What a proof needs |
|---|---|---|
| **FIFO among isomorphic groups** (study/cpsat-bounds, docs/research/cpsat-bound-diagnosis.md "Dominance", 8b4fbb84) | Some optimal schedule issues the k-th op of every group in group order, on every corresponding op pair | A class proof over G groups of one template, with shared producers and readers. The argument relabels ops by issue order per op: edges hold because sorting keeps `a_j >= b_j + l`, resource use is unchanged, and live words do not increase. The scratch step needs Z3 with scratch modelled. By its author's account it breaks under encoding-dependent latency, split lanes, and differing address ops. A proof must cover those cases or restrict to fixed-latency, unshifted, structurally identical pairs. It is pattern-class if proved |
| **Group order across different address setups** (cpsat-search, 2026-12-01; export 15abdfad, r3b56) | One anchor chain over **all** groups, in index order, is valid, although groups 0-2 differ from groups 3 and up in their address setup. Group 0 reads `s0`. Group 1's constant 8 has an ALU alternative. Group 2 reuses the shared init constant 16. The checked orbit covers only groups 3 to G-1, and nothing at all with the const generator of feat/const-alt-dominance, where 8g derives from earlier groups' constants and so chains the groups | **Not a class fact as proposed.** The swap must carry the setup with it, and the setups are not interchangeable: group 0 has no constant op whose slot could take group b's constant; group 1's ALU encoding is not available to group b; group 2's constant has readers outside the group, so moving it changes their rows and scratch. The fallback, "the setup has slack, so it can be re-derived for any permutation", depends on each instance's slack. It could be certified per instance (`Q_le` with a validated `U`, section 6.1) but not for the class. **OBSERVATION**: `scripts/research/group_setup_chain_search.py` (Z3 Optimize on tiny random instances with these four setup kinds, no scratch) found 0 of 30 instances where the index-order chain raised the optimum. That supports an H row with measurements, not D. The route to D is emitter-side: a uniform per-group setup template with no cross-group operands, which makes the groups an orbit again (so `group_symmetry.rs` and GS1 apply) |
| **Promote rows 4, 7 and 8 to class proofs** | Sound for every graph, not only the sampled ones | RB and MR are per-op inequalities over heads and tails, so induction over a topological order with uninterpreted work counts is plausible. GS1 is the sorting argument plus scratch, the same obligation as FIFO |
| **Zero-word operands in the model** (row 18) | Remove the switch-off; this adds alternatives, so the model is a superset | A model change: an operand slot with no precedence and no lifetime. CA1 then applies unchanged, with `has(0)` true |
| **Inactive-variable pinning** (Unison style; literature doc item 5) | Fix the variables of an unselected alternative | A don't-care argument: no row reads them while the literal is off. Checkable by scanning an exported proto |
| **Inefficient-mode dominance for SelectChoice and VALU shift** | One encoding never wins in some contexts | Must handle families 2 and 7. Counts do not decide cycles (general_decomposition_method.md C3). Expect fronts (section 6), not binary dominance |
| **Greedy ALAP cap** (row 12) | Some optimum lies within greedy + K | Unlikely to be provable. Remove the cap instead (windows, staged solves) |

## 8. How to add a dominance fact

1. **State the claim and its class.** Name the restriction, the map `φ`, the parameters and the
   assumed rows. Go through the checklist (section 3). Give the reuse condition for a
   pattern-class fact, or say the fact is kernel-specific.
2. **Write the proof file**, `verification/<topic>.py`, in the style of
   `verification/lane_model.py` and `verification/const_alt_dominance.py`:
   - the docstring gives the rows encoded, the class, and the assumptions taken;
   - each check returns `(name, result, seconds, stats)`;
   - use unbounded `Int`s and uninterpreted functions, never sampled values (random instances
     count as CHECKED-INSTANCE);
   - add an expected-SAT check for the wrong variant;
   - confirm the premises alone are satisfiable.
3. **Register it** in `verification/verify.py` (`THEOREM_CHECKS` and the expected-SAT set), then
   run `./scripts/test.sh proofs` (seconds, shallow tier).
4. **Add a ledger row** (section 4) with level, scope, status and check names, and update the
   counts.
5. **Pin the implementation to the proved form**, with a test that fails if the code drifts.
   Examples: tests/test_cpsat_lane_model.py scans exported row shapes; the filter's Rust test
   checks that 0 is in the operand set. If the proof assumes some row shape is absent, scan an
   exported model for that shape.
6. **Check compatibility.** If the fact is used together with other D rules, give one `φ` for all
   of them, or say which combinations are not covered.
7. **Report honestly.** Results quote the H rows in force. A restricted optimum is never called
   an optimum of the problem.

## 9. Prior art, and what may be distinctive here

**Standard, with precedents:**

- **Dominance relations and dominance-breaking constraints in CP.**
  - Chu and Stuckey, CP 2012, https://people.eng.unimelb.edu.au/pstuckey/papers/dominance.pdf.
  - Chu and Stuckey, *Constraints* 20 (2015), doi:10.1007/s10601-014-9173-7: correctness and
    compatibility of symmetry, conditional symmetry and dominance breaking.
  - The OR survey (docs/research/recent_or_survey.md section 4.4) records their warning: static
    left-shift dominance rows slowed Chuffed 8x.
- **Automatic dominance detection.**
  - Lee and Zhong, IJCAI 2020, https://www.ijcai.org/proceedings/2020/0166.pdf, and the AIJ 2023
    follow-up. They derive dominance-breaking nogoods from a MiniZinc model automatically. This
    is the closest precedent for proving a dominance from the model once, though it works over
    variable assignments rather than a compiler's encoding alternatives.
  - CP-SAT's `VarDomination` presolve (section 0), which works per instance and syntactically.
- **Certified dominance per run.** VeriPB with dominance rules (Bogaerts, Gocht, McCreesh,
  Nordström, https://arxiv.org/pdf/2203.12275). These are instance certificates, not class
  proofs.
- **Scheduling.** Exchange arguments; inefficient-mode dominance (Sprecher, Hartmann and Drexl
  1997); mode deletion (Stürck 2017). See general_decomposition_method.md section 6.2.
- **Optimal instruction scheduling.** Malik, McInnes and van Beek; Heffernan and Wilken's
  superior subgraphs; Shobaki et al.'s register-pressure-aware dominance
  (docs/research/optimal_instruction_scheduling_literature.md sections 1.4, 1.5 and 9).
- **Instruction selection.** Unison (TOPLAS 2019, arXiv:1804.02452) and Hjort Blindell's CP
  selection keep one optimum by dominance breaking. Unison pins inactive variables.
- **Pareto and two-sided bounds.** Gadegaard, Nielsen and Ehrgott; Parragh and Tricoire; Hooker's
  logic-based Benders (pareto_bound_sets.md).

**What may be distinctive (low confidence).** We have not found a published case that combines
all three of the following:

1. dominance among the *encoding alternatives* of a compiler's instruction selection, feeding
   one CP-SAT scheduling model with scratch liveness;
2. that dominance proved by SMT once per **pattern class** (unbounded operand values,
   uninterpreted producer maps and cycles, checked against the model's actual row shapes), so
   that it acts as domain-specific presolve ahead of the general solver;
3. a ledger that labels every restriction D or H with its scope, so that "OPTIMAL" is always
   qualified by the debts in force.

What we searched: the two research documents above and their sources; web searches for automated
or SMT-verified dominance rules in scheduling and CP; web searches for dominance pruning of
instruction-selection alternatives in integrated scheduling (Unison, Hjort Blindell, van Beek).

Each of the three items has precedents on its own, and the combination may be an application
rather than a new technique. We claim no more. One point in its favour: the first prose dominance
argument written for this model (214ffb55) was wrong in a way review could miss (the zero word),
and the class proof found that in under a second.
