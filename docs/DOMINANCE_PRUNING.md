# Dominance pruning: removing choices from the CP-SAT model only when they are dominated

This is the canonical document for one rule of the project: **optimisation choices belong to
CP-SAT, and a choice may be left out of the model only if it is dominated**. Here "dominated"
means some optimal solution never needs the choice. The rule applies to encoding alternatives,
part of a variable's domain, and orders between ops. Where possible the dominance is proved
once, for a whole class of problems, so the pruning applies to every instance of the class
without re-solving. This document defines the terms, gives the proof pattern, keeps the ledger
of every pruning and restriction in the model and in Stage 1, works through one example (the
ConstChoice ALU-alternative subset filter) and lists the open candidates.

Machine-checked part: `verification/const_alt_dominance.py` (`./scripts/test.sh proofs`, checks
`CA1` to `CA4`). Code references are to `origin/main` at 476e8cbe unless a branch or commit is
named.

## Contents

1. [Definitions](#1-definitions)
2. [The proof pattern](#2-the-proof-pattern)
3. [Ledger](#3-ledger)
4. [Worked example: the ConstChoice subset filter](#4-worked-example-the-constchoice-subset-filter)
5. [Open candidates](#5-open-candidates)
6. [How to add a dominance fact](#6-how-to-add-a-dominance-fact)
7. [Prior art, and what may be distinctive here](#7-prior-art-and-what-may-be-distinctive-here)

## 1. Definitions

**Model.** `M` is the CP-SAT model of one emitted SSA program (`scheduler_rs/src/cpsat_scheduler/`).
Its solutions are schedules `S`. Each schedule fixes an issue cycle for every op, the
encoding literals (ConstChoice, SelectChoice, VALU shift, vbroadcast elimination) and lane
cycles, and it satisfies every row. Its objective is `f(S)`: the makespan, plus the
tie-breaker by default.

**Restriction.** A restriction `R` is anything that makes the feasible set smaller: an
alternative left out, a domain narrowed, an ordering row added, a literal fixed. `M ∧ R` is the
restricted model.

**Dominated restriction.** `R` is *dominated* (label **D**) if `min f(M ∧ R) = min f(M)`: some
optimal schedule of `M` satisfies `R`. A *dominance argument* proves this with a map
`φ : feasible(M) → feasible(M ∧ R)` such that `f(φ(S)) <= f(S)`. The map is the schedule
transformation (exchange, swap, sort). It must be total: defined on every feasible schedule,
not only on the optimal ones a solver happens to return.

**Dominated alternative.** An alternative X of a choice is dominated by an alternative Y when
the map "use Y instead of X, change nothing else" is such a `φ`. Removing X is then a
dominated restriction, provided Y stays in the model (see the superset rule below and CA2).

**Heuristic restriction** (label **H**). Any restriction without a dominance argument. Under an
H restriction, CP-SAT's "OPTIMAL" means optimal for the restricted model and never for the
problem. Every result names the H restrictions in force. They are debts: each one is either
removed or proved D.

**Class.** A class is the set of instances a proof quantifies over. It states its parameters:
the number of ops, groups, constants and rounds, the operand values, the producer maps and the
cycles. It also states the rows it assumes the model has. Three kinds of evidence differ in
strength:

| Kind | What it shows | Example |
|---|---|---|
| **Class proof** (PROVED-CLASS) | A solver (Z3) shows that no instance of the stated class violates the claim. The free symbols are unbounded integers or uninterpreted functions, never sampled. | `CA1-subset-swap`, `LANE-sort-dag` |
| **Instance check** (CHECKED-INSTANCE) | The claim holds on the instances that were built. These may be random graphs, many of them; the result is still a test. | `RB1-bounds-sound` (random graphs), `GS1-anchor-chain` (80 random instances) |
| **Prose argument** (ARGUED) | A human-readable exchange argument. Nothing checks it, and it can be wrong. | The c3a4edaf doc comment, which turned out to be wrong (section 4) |

Z3's role (user ruling, 2026-12-01): Z3 is not a stronger solver than CP-SAT and does not
solve instances. It proves dominance for a whole class once, so the pruning applies without
re-solving. A Z3 run on one instance is a test.

**Superset rule** (user, 2026-12-01). A feature that only *adds* alternatives gives a model
whose feasible set contains the old one, so its optimum is at most the old optimum. If CP-SAT
does worse with the feature, then exactly one of these holds:

- (a) one of the solves did not reach OPTIMAL;
- (b) the new model is not a superset, because the feature also removed or changed options;
- (c) there is a bug.

Dominance pruning is the one admissible way to make a model smaller without giving up this
guarantee. A pruned model is not a superset, but its optimum equals the unpruned one. The
superset test still applies: fix the control's solution in the feature model (the window
probe's all-fixed check). If that solution is infeasible only because of the pruning, the
pruning must be D.

**Weak versus strict.** A dominance keeps *one* optimum, not all of them (ties can be cut). That
is what CP-SAT needs. Two dominance rules can each keep an optimum while their conjunction
keeps none, because each may cut the optimum the other kept. So every combination of D rules
used together needs its own argument. The standard condition is compatibility (Chu and Stuckey,
section 7): one map `φ` that serves all the rules together, or rules whose maps commute.

## 2. The proof pattern

A dominance proof is an exchange argument written as a schedule transformation `φ`. The proof
has three steps:

1. **State `φ`.** Say what it changes (an encoding literal, cycles, a permutation of groups) and
   what it keeps.
2. **Show `φ(S)` is feasible for every constraint family of the model.** Do this for every
   feasible `S`, not only the optimal ones.
3. **Show `f(φ(S)) <= f(S)`.** This covers the makespan and the tie-breaker. If the proof covers
   the makespan only, the restriction is valid only under `--cpsat-objective makespan`, and the
   proof must say so.

For composition, prove that one application of `φ` works from *any* feasible schedule; induction
then covers any number of applications. This is how `LANE-sort-dag` (one compare-exchange step)
and `CA1` (one swap) cover a whole model.

### Checklist: constraint families a dominance proof must address

The rows are those of `model.rs` and `op_times.rs`. For each family, the proof states that `φ`
preserves it, or that the family cannot be affected (with the reason).

| # | Family | Where | What typically breaks |
|---|---|---|---|
| 1 | Slots per engine (ALU 12, VALU 6, Load 2, Store 2, Flow 1), optional intervals per encoding | model.rs section 8 | An alternative that moves work between engines; a split shift's two cycles |
| 2 | Precedence with **encoding-dependent latency** (`visible`, `last_read_end`, the multiply-add path of a select: 2 against 1 for vselect) | op_times.rs, model.rs section 5 | Sorting or exchanging ops whose latencies depend on their encodings |
| 3 | Conditional precedences of alternatives (`const_choice_prec_*`, select paths, eliminated vbroadcast readers) | model.rs section 6 | An alternative that waits on producers the other does not |
| 4 | **Enabledness** of an alternative (switched off when an operand has no producer: reserved zero word, earlier section) | model.rs:1514-1531 | Removing X in favour of Y when Y is switched off and X is not (section 4) |
| 5 | Memory edges (`SsaOp::mem_deps`: RAW latency 1, WAR 0, WAW 1) | memory_deps.rs | Reordering loads and stores; empty in today's kernels, but a proof must say so |
| 6 | **Scratch liveness**: the CP-SAT cumulative (`[def, last_read)` on the phase timeline) and address assignment's rule (which also extends AluDerive operand lifetimes and the multiply-add hold) | model.rs section 8 scratch, address_assign.rs | Any change of reader set or read cycle; scratch is where makespan-only dominances fail (Shobaki et al.: 50.2 % of makespan-safe edges were pressure-safe) |
| 7 | **Lanes of shifted ops** (per-lane cycles, completion, lane-wise precedence) | model.rs section 6, `verification/lane_model.py` | Sorting ops when lanes wait lane by lane (LANE-sort-lane-specific-producers) |
| 8 | Domains: ASAP/ALAP, the greedy cap, the horizon, the resource-aware bounds, the makespan domain | bounds.rs, resource_bounds.rs | `φ(S)` moves an op outside a tightened domain. A sound tightening excludes no schedule of the model, so this holds automatically only for tightenings proved for the model as pruned |
| 9 | Other rows: symmetry rows, makespan rows, window pins, section boundaries (live-in / live-out) | model.rs, makespan_rows.rs, window.rs | Composition with another restriction (compatibility) |
| 10 | Objective: makespan, tie-breaker (sum of completion cycles) | model.rs section 10 | `φ` that moves an op later but keeps the makespan (valid for `--cpsat-objective makespan` only) |

## 3. Ledger

The status of each row is exactly one of:

- **PROVED-CLASS**: Z3, with the check name.
- **CHECKED-INSTANCE**: tests or instance checks only.
- **ARGUED**: prose only.
- **HEURISTIC**: a debt; it must be listed with results.
- **UNSOUND-REMOVED**: shown to exclude an optimum, and removed or kept out.

"Default" says whether the restriction is in force in a default build.

| # | Restriction | Where | What it removes | Class covered | Default | Status | Evidence |
|---|---|---|---|---|---|---|---|
| 1 | Sorted lanes (`--cpsat-lane-model sorted`) | model.rs section 6, `CpsatLaneModel` | 8! lane permutations per shiftable op | Every row shape in the DAG, unbounded integers; composition per row checked by test | off | PROVED-CLASS | `LANE-sort-dag`, `LANE-network-sorts`; tests/test_cpsat_lane_model.py; docs/CPSAT_LANE_MODEL.md |
| 2 | Pinned lanes of unshifted ops (`pinned`) | same | Free lane variables of unshifted ops | Same | off | PROVED-CLASS | `LANE-pin-dag`, `LANE-pin-unconditional-precedence` |
| 3 | Sorted and pinned together | same | Both | Same | off | PROVED-CLASS | `LANE-sorted-pinned-dag` |
| 4 | Checked group symmetry: one anchor per identical group, in a chain (`--cpsat-symmetry-rows checked`) | cpsat_scheduler/group_symmetry.rs | Group permutations | 80 random small instances (2 to 4 template ops, 2 to 3 groups); sorting argument in the docstring | off | CHECKED-INSTANCE | `GS1-anchor-chain` (verification/group_symmetry.py) |
| 5 | Declared symmetry rows `sym_ord_*`, `sym_lex_*` | model.rs:1098, 1167 | Orders inside an ordering group, and one anchor per round | None. GS2 and GS3 show both patterns can raise the optimum | **on** (`declared`) | HEURISTIC | BUGS.md "Emission-declared symmetry rows are not justified"; `GS2-two-anchors`, `GS3-within-group` (SAT) |
| 6 | Symmetry-aware ASAP tightening from the declared ordering | bounds.rs:999 | Early cycles of ordered ops | Valid only with row 5 | **on** (`energetic`) | HEURISTIC | CLAUDE.md `--asap-alap-tightening`; inherits row 5 |
| 7 | Resource-aware issue-cycle bounds (`energetic`) | resource_bounds.rs | Early and late cycles | Random small graphs with every op kind (ConstChoice counts no slot, so the ALU alternatives are covered as a relaxation) | **on** | CHECKED-INSTANCE | `RB1-bounds-sound` (verification/resource_bounds.py); docs/ENERGETIC_REASONING_FOR_UNIT_TASKS.md |
| 8 | Makespan rows (`--cpsat-makespan-rows static/bucketed`) | makespan_rows.rs | Makespans below static head/tail bounds | Random small graphs | off | CHECKED-INSTANCE | `MR1-rows-sound`, `MR2-rows-sound-bucket-1` |
| 9 | Old per-group counting rule (`tighten_asap_alap_by_slots`) | removed | Earliest cycles raised by counting | (counterexample) | removed | UNSOUND-REMOVED | `RB-old-counting-rule` (SAT); ENERGETIC_REASONING doc |
| 10 | R_precedence_demand slot tightening | never shipped | Demand-window exclusions | (counterexample: 3-op chain) | removed | UNSOUND-REMOVED | docs/ASAP_ALAP_SLOT_TIGHTENING.md "Rules tried and proved unsafe" |
| 11 | T7 slot tightening ("some feasible schedule remains") | replaced by R_precedence_only | Slot exclusions | (counterexample 2r/16b: 368 against 36) | removed | UNSOUND-REMOVED | docs/SLOT_TIGHTENING_T7_COUNTEREXAMPLE.md; `T7-*` checks |
| 12 | Greedy ALAP cap: latest cycle at most greedy cycle + 15 (`--cpsat-greedy-alap-slack`) | model.rs:657 | Everything later than the cap | None | **on** | HEURISTIC | CLAUDE.md; config.rs:347 |
| 13 | Horizon `greedy makespan + 20`, raised to the max-latency path and to the number of ops | model.rs (horizon), config.rs:349-360 | Schedules longer than the horizon | The two raises are meant to make it hold for every optimum; no proof that an optimum fits | **on** | ARGUED | CLAUDE.md `--cpsat-horizon-*`. Without the raises (`--no-…`): HEURISTIC |
| 14 | Capacity lower bound as the lower end of the `makespan` domain (`compute_capacity_lower_bound_global`) | bounds.rs:389, model.rs:3555 | Makespans below the bound | **Not valid when a ConstChoice has an enabled ALU alternative**: it counts every constant on Load or Flow | **on** | HEURISTIC (a bound that is not a relaxation; open bug) | `CA4-capacity-bound-ignores-alu` (SAT: bound 3, schedule of 2); BUGS.md |
| 15 | ConstChoice ALU alternatives: at most 2 per constant (`take(2)`) and derivation depth 4 (values up to 15) | types.rs:812, emit_ssa.rs:787 | Every other one-op derivation | None | **on** | HEURISTIC | WORKER_RULES "Only dominated options may be removed"; replaced by row 16 on its branch |
| 16 | ConstChoice subset filter: remove X if another alternative reads a subset of X's operand values, **zero included** | branch feat/const-alt-dominance (c3a4edaf), to be corrected | Dominated derivations | Any operand values, any producer map (whole kernel and section solves), any schedule, both scratch timelines | branch only | PROVED-CLASS | `CA1-subset-swap`, `CA2-filter-order` |
| 17 | The same filter **as written in c3a4edaf** (0 left out of operand sets) | c3a4edaf `const_alu_operand_set` | Also removes alternatives that only a switched-off or later-waiting zero-reading alternative "dominates" | (counterexample) | branch only; must not land as written | UNSOUND-REMOVED | `CA1-zero-excluded` (SAT); `CA3-instance-optimum` (optimum 2 to 3) |
| 18 | ALU alternatives reading the reserved zero word are switched off (`const_choice_off_*`) | model.rs:1520-1531 | Sub{0, b} and similar | None (the model cannot name a producer for the zero word) | **on** | HEURISTIC | model.rs comment; fix: an operand slot without a precedence |
| 19 | Section solves switch off ALU alternatives whose operand comes from an earlier section | model.rs:1514-1531 | Cross-section derivations | None | on in per-section repair | HEURISTIC | model.rs comment |
| 20 | DCE drops ConstChoice alternatives naming a removed constant (`drop_alternatives_without_producer`) | emit_ssa.rs:1382 | Derivations from dead constants | Argument: instead of producing a dead c and deriving v from it, produce v with c's encoding in c's slot. v is visible earlier and no more words are live, since c's word is gone | **on** | ARGUED | BUGS.md (fixed entry, DCE left ConstChoice ALU alternatives) |
| 21 | Fixed emission (flags, `--emission-plan`) chosen before CP-SAT | generate_ssa_kernel.py, Stage 1 | Every other encoding of the tree access, rewrite and plan | None | **on** | HEURISTIC | WORKER_RULES "Options are for ablation"; Stage 1 is the replacement |
| 22 | Per-section feasibility solves (sections fixed, choices fixed outside) | tick_tock_ssa/mod.rs | Cross-section moves | None | when greedy exceeds budget | HEURISTIC | CLAUDE.md "Three-phase" |
| 23 | Window probe: everything outside the window pinned | window.rs | All moves outside the window | None (analysis only) | off | HEURISTIC | docs/WINDOW_OPTIMALITY_PROBE.md |
| 24 | `--scratch-model pools` (8 N_v + N_s <= budget) | model.rs scratch | Schedules that fit by words but not by pools | None (a sufficient condition) | off | HEURISTIC | docs/ALLOCATION_CONJECTURES.md |
| 25 | `--cpsat-scratch-time cycle` | model.rs scratch | Schedules that fit with same-cycle reuse | None (overcounts by 46 to 80 words) | off | HEURISTIC | CLAUDE.md; `scripts/scratch_time_overcount.py` |
| 26 | Stage 1: record d3 / d5 literals fixed off | scripts/research/stage1_features.py:94-95 | Record encodings | None | on in Stage 1 | HEURISTIC | `RESTRICTIONS` |
| 27 | Stage 1: grandchild banks fixed on | stage1_features.py:96 | Bank-off plans | None | on in Stage 1 | HEURISTIC | same |
| 28 | Stage 1: in-place CHAIN all or nothing, graded memory contract only | stage1_features.py:97 | Partial chains | None | on in Stage 1 | HEURISTIC | same |
| 29 | Stage 1: offers assumed additive | stage1_features.py:101 | Interaction terms | None | on in Stage 1 | HEURISTIC | same; general_decomposition_method.md C3 (aggregate dominance REFUTED) |
| 30 | Stage 1: record exclusions (placeholders) | stage1_features.py:102 | Overlap sites, banks | None | inert while records are off | HEURISTIC | same |
| 31 | Alternative groups H-shift: no shifting inside a group implementation | draft #327 | Shifted implementations | None | branch | HEURISTIC | #327 body; ~/.cache/…/alternative_groups.md |
| 32 | Alternative groups H-sym: checked symmetry ignores groups | draft #327 | Symmetry rows over offering ops | None | branch | HEURISTIC | same |
| 33 | Alternative groups H-window: window and section solves offer no groups | draft #327 | Group choices in windows | None | branch | HEURISTIC | same |
| 34 | Alternative groups H-choice: ConstChoice and SelectChoice never in a group | draft #327 | Mixed groups | None | branch | HEURISTIC | same |
| 35 | H1 (#276): at most two new header-lane derivations per constant | #276 | Further derivations | None | branch | HEURISTIC | alternative_groups.md |
| 36 | H5: the bidirectional shift applies only to true lane maps | alternative groups | Other maps | None | branch | HEURISTIC | same |

**Counts by status** (36 rows):

| Status | Rows | Count |
|---|---|---|
| PROVED-CLASS | 1, 2, 3, 16 | 4 |
| CHECKED-INSTANCE | 4, 7, 8 | 3 |
| ARGUED | 13, 20 | 2 |
| HEURISTIC | 5, 6, 12, 14, 15, 18, 19, 21-36 | 23 |
| UNSOUND-REMOVED | 9, 10, 11, 17 | 4 |

Default build: rows 5, 6, 12, 14, 15 and 18 are HEURISTIC and in force. So a default CP-SAT
"OPTIMAL" is optimal for a model restricted by all six. Rows 7 and 13 are in force with only
instance or prose support. Row 14 can exclude the optimum outright whenever an ALU-derived
constant decides the bound (CA4). It is filed in BUGS.md.

Not in the ledger, because they are equivalences, not restrictions: the emission rewrites
R8 to R39 (`verification/rewrites.py`), which prove that two programs write the same memory,
and the phase scratch timeline (A8, `verification/allocation_conjectures.py`), which is model
fidelity.

## 4. Worked example: the ConstChoice subset filter

### 4.1 The claim

A ConstChoice op `C` materialises one constant value. Its alternatives are Load, AddImm (flow)
and one-op ALU derivations `Add{a,b}`, `Sub{a,b}`, `Mul{a,b}`, `Shift{base,s}`. Each derivation
is one scalar ALU op that reads two constant registers; the shift amount is a register too
(`ConstEncoding::dependencies`, types.rs:492).

Commit c3a4edaf on `feat/const-alt-dominance` makes two changes:

- It replaces the two caps of row 15 with every one-op derivation (`compute_const_alu_alternatives`).
- It removes X when another alternative Y has an operand set that is a strict subset of X's, or
  an equal set and an earlier position in the list.

Its argument, a doc comment that is neither compiled nor checked:

> Y waits on a subset of X's producers and extends the lifetime of a subset of the values X
> reads, at the same cycle, on the same engine; so any schedule using X stays feasible, with
> the same makespan and no more scratch, using Y.

The operand set is `const_alu_operand_set`, which **drops 0** ("the reserved zero word: no
producer, never freed").

### 4.2 Checking the argument family by family

The map `φ` is: same cycle `t` for every op, and `C` switches from X to Y.

| Family | Holds? | Why |
|---|---|---|
| 1 Slots | yes | Both alternatives are one ALU interval of size 1 at `t` (model.rs section 6b) |
| 2 Latency | yes | Every encoding is issued at `t` and visible at `t + 1`. Consumers and the makespan cannot tell the alternatives apart |
| 3 Conditional precedence | **only if the set includes every operand** | `const_choice_prec_*`: chosen ⇒ `t >= visible(producer(v))` for both operands. When 0 has a producer (`emit_const_choice(0)` at emit_ssa.rs:2165 puts 0 in `const_cache`), Y = Sub{0,b} waits on it and X may not |
| 4 Enabledness | **only if the set includes every operand** | model.rs:1514-1531 switches an alternative off unless both operands have a producer. With the zero word reserved and no producer for 0, Sub{0,b} is always off; it "dominates" X, X is removed, and nothing is left. Section solves switch off alternatives with operands from earlier sections, which is the same shape |
| 5 Memory | n/a | ConstChoice has no memory location |
| 6 Scratch | yes (pointwise) | A read of v at `t` extends v's word to at least `t + δ` (address assignment, address_assign.rs:424; δ = 0 phase, 1 cycle). A subset of readers gives an end that is no later for every value, so no more words are live in any cycle. The CP-SAT cumulative has no term for these reads (`scratch_readers_by_vreg` sees `Operand::Imm` only), so the model's own scratch rows do not change. That gap between model and allocator is separate from this filter |
| 7 Lanes | n/a | ConstChoice is not shiftable |
| 8 Domains | yes, with a caveat | ConstChoice's ASAP/ALAP do not depend on the alternative list. The resource-aware bounds count no slot for constants (a relaxation). But the capacity lower bound (row 14) ignores ALU alternatives entirely, so it is not valid with or without this filter (CA4) |
| 9 Other rows | yes | `group_symmetry.rs` compares alternatives' producers. It is proved for whatever model it is given, so it stays sound on the pruned model. The window probe's hint falls back to Load when the reference used a removed X (a hint, not a row) |
| 10 Objective | yes | Every cycle is unchanged, so the makespan and tie-breaker are unchanged |

The other adversarial questions:

- **Different op kinds on one engine.** Add, Sub, Mul and Shift are all one ALU slot with
  latency 1, so equal sets of different kinds are interchangeable. The tie-break by position
  keeps one of them.
- **AluDerive lifetime extension of producer registers.** Covered by family 6. A subset reads
  fewer registers, so it extends fewer lifetimes.
- **Operands with different last-use times.** Family 6 again: each value's end is
  `max(other readers, t + δ)` and can only move earlier. The comparison is per value, so
  different last-use times do not matter.
- **A dominating operand kept alive only by this use.** If Y's operand v were kept alive only by
  Y, then X reads v too (subset), so X keeps it alive as well. Under DCE, a constant whose only
  "use" is an alternative is dropped together with every alternative that names it (row 20),
  and that happens before the filter's choice matters.
- **Self-reference and cycles.** If Y reads `C`'s own value (or a value derived from it), then
  X reads it too, so X is just as infeasible. The proof's uninterpreted `vis` covers this,
  including `vis(v) = t + 1`.
- **Ties and the reserved zero word.** These are the gap (families 3 and 4).
- **Transitivity.** Removal is safe only if every removed alternative has a *kept* dominator.
  CA2 proves the removal relation is a strict partial order for sets of any size, and a finite
  strict partial order has minimal elements below every element.

### 4.3 What Z3 says

`verification/const_alt_dominance.py`:

| Check | Expected | Result | Meaning |
|---|---|---|---|
| `CA1-subset-swap` | UNSAT | UNSAT | **Class proof.** With 0 included in operand sets, no feasible schedule using X becomes infeasible by using Y. The class: unbounded integer operand values (any sign, equal operands, zero); uninterpreted producer existence, visibility, definition and other-reader end (whole kernel and section solves); any cycle, other ALU load, consumer and makespan; both scratch timelines |
| `CA1-zero-excluded` | SAT | SAT | **Counterexample** to the filter as written: X = {3, 4} enabled; Y = Sub-like {3, 0} passes the test with 0 left out, and Y breaks a row (switched off, or waiting on 0's producer) |
| `CA2-filter-order` | UNSAT | UNSAT | **Class proof.** The removal relation is irreflexive and transitive for all sets (Z3 arrays) and all list positions |
| `CA3-instance-optimum` | SAT | SAT | **Instance.** Value -3, available {0, 3, -6}, zero reserved. The ported filter as written keeps only Sub{0, 3} (off in the model); corrected, it also keeps Add{-6, 3}. With three loads and one flow op beside the constants, a 2-cycle schedule exists with Add{-6, 3} and none without it: the optimum goes from 2 to 3 |
| `CA4-capacity-bound-ignores-alu` | SAT | SAT | **Instance**, a separate finding: the ported capacity bound for the same instance is 3, and Z3 finds a 2-cycle schedule |

Assumptions that are taken, not derived (all stated in the module docstring):

- The rows naming an ALU alternative are only those listed. They were read from model.rs; no
  test pins this.
- Every ALU alternative is one ALU slot with latency 1.
- Each alternative computes the value. This is an exact integer identity, tested in Rust on the
  branch.

### 4.4 Correction

Define the operand set as every value read, zero included:

```rust
pub fn const_alu_operand_set(enc: &ConstEncoding) -> BTreeSet<i64> {
    enc.dependencies().into_iter().collect()   // Load / AddImm: empty
}
```

The proof needs exactly this: enabledness is *antitone* in the operand set (if Y is off, some
operand of Y has no producer, that operand is also X's, so X is off too), and precedence and
scratch are monotone in it. With zero included, Sub{0, b} can only remove alternatives that also
read 0, which are switched off in the same models.

A Rust test should pin the corrected form against the proof:

- `alts(-3, {0, 3, -6})` contains `Add{-6, 3}`;
- for random small available sets, no kept alternative's full dependency set contains another
  kept one's.

nwb-broadcasts (the branch's author) was told on 2026-12-01.

## 5. Open candidates

| Candidate | Claim | What a proof needs |
|---|---|---|
| **FIFO among isomorphic groups** (study/cpsat-bounds, docs/research/cpsat-bound-diagnosis.md "Dominance", at 8b4fbb84) | Some optimal schedule issues the k-th op of every group in group order, on every corresponding op pair (not one anchor per group) | A class proof over G groups of one template, with shared producers and readers. The argument: relabel by issue order per op. Edges hold because sorting keeps `a_j >= b_j + l`, and resource use is unchanged. The claim that live words never increase relies on `#groups with all readers done >= min_r N[r,t]` becoming an equality, and that needs Z3 with scratch modelled. It breaks, by its author's account, under encoding-dependent latency (multiply-add select 2 against vselect 1), split lanes of shifted ops (cf. LANE-sort-lane-specific-producers) and groups that differ in address ops. A proof must either cover these or restrict the rows to op pairs with fixed latency, no shift and identical structure (checked as `group_symmetry.rs` does) |
| **Promote GS1, RB1 and MR1 to class proofs** | Rows 4, 7 and 8 are sound for every graph, not just the sampled ones | RB and MR are per-op inequalities over heads and tails. A symbolic-graph proof (induction over a topological order with uninterpreted work counts) is plausible. GS1 is the classic sorting argument plus scratch, the same obligation as the FIFO candidate |
| **Zero-word operands in the model** (row 18) | Lifting the switch-off adds alternatives (superset) | A model change, not a proof: an operand slot with no precedence and no lifetime. Then CA1 applies unchanged, with `has(0)` true |
| **Inactive-variable pinning** (Unison style; literature doc, item 5 of its table) | The variables of an unselected alternative can be fixed to a function of the selected one | A don't-care argument: no row reads them when the literal is off. This could be mechanically checked by scanning the exported proto for unconditional rows over them |
| **Inefficient-mode dominance for SelectChoice and VALU shift** | One encoding is never better in some contexts, e.g. a shift when VALU has a free slot | It must face family 6 (lanes) and the fact that the counts do not determine cycles (general_decomposition_method.md C3, REFUTED for aggregates). Expect conditional dominance only |
| **Greedy ALAP cap** (row 12) | Some optimum lies within greedy + K | Unlikely to be provable in general. The route is to remove it (window probes, staged solves), not to prove it |
| **Capacity bound** (row 14) | Make it a relaxation | Add an ALU option for constants that have an enabled ALU alternative: `y` on Flow, `w` on ALU (with `alu_ops + w`), the rest on Load. Then rerun CA4 expecting UNSAT on the instance, and add a class proof that the bound is at most every schedule's makespan |

## 6. How to add a dominance fact

1. **Write the claim and the class.** Name the restriction, the map `φ`, the parameters the
   proof quantifies over, and the rows it assumes. Go through the checklist in section 2 and
   say, for each family, preserved, not affected (why) or not covered (then the claim is
   conditional on that).
2. **Write the proof file** `verification/<topic>.py` in the style of
   `verification/lane_model.py` and `verification/const_alt_dominance.py`:
   - The module docstring has the rows encoded, the class, and the assumptions taken.
   - Each check returns `(name, "sat"|"unsat"|..., seconds, stats)`.
   - Use unbounded `Int`s and uninterpreted functions for everything the class quantifies over.
     Random instances are allowed, but they are labelled CHECKED-INSTANCE.
   - Include at least one expected-SAT check (the wrong variant, or a case the rule must
     exclude), so the encoding can be seen to tell right from wrong.
   - Check that the premises alone are satisfiable, so the UNSAT is not vacuous.
3. **Register it.** Add the file's `*_CHECKS` to `THEOREM_CHECKS` and its `EXPECT_SAT` to the
   expected set in `verification/verify.py`, then run `./scripts/test.sh proofs` (Z3, seconds,
   shallow tier).
4. **Add a ledger row** in section 3 with the check names, and update the counts.
5. **Pin the implementation to the proved form.** Add a Rust or Python test that fails if the
   code's rule drifts from the encoded rule. Examples:
   - tests/test_cpsat_lane_model.py checks every row shape of an exported model;
   - for the subset filter, a unit test on `const_alu_operand_set` including 0.

   If the proof assumes the model has no rows of some shape, the test should scan an exported
   model for that shape.
6. **Check compatibility.** If the new rule is used together with other D rules, show one map
   serving all of them, or say which combinations are not covered.
7. **Report.** Results quote the H rows in force (section 3) and never call a restricted optimum
   an optimum of the problem.

## 7. Prior art, and what may be distinctive here

**Standard, with precedents:**

- **Dominance rules and dominance-breaking constraints.** In CP generally:
  - Chu and Stuckey, "A generic method for identifying and exploiting dominance relations"
    (CP 2012), https://people.eng.unimelb.edu.au/pstuckey/papers/dominance.pdf;
  - Chu and Stuckey, *Constraints* 20 (2015), doi:10.1007/s10601-014-9173-7. The latter is a
    generic correctness and compatibility argument for symmetry, conditional symmetry and
    dominance breaking constraints.

  The recent OR survey (docs/research/recent_or_survey.md section 4.4) records their warning:
  static left-shift dominance rows slowed Chuffed 8x on PSPLIB J60.
- **Automatic detection of dominance.** Lee and Zhong, IJCAI 2020
  (https://www.ijcai.org/proceedings/2020/0166.pdf), and the AIJ 2023 follow-up: they derive
  dominance-breaking nogoods automatically from a MiniZinc model, as a constraint problem. This
  is the closest precedent for "prove a dominance once from the model, not per solve", but it
  works on nogoods over variable assignments rather than on alternatives of a compiler's
  instruction selection.
- **Certified dominance.** VeriPB proof logging with dominance rules (Bogaerts, Gocht, McCreesh,
  Nordström, https://arxiv.org/pdf/2203.12275) certifies the reasoning of each *run*: these are
  instance certificates, not class proofs.
- **Scheduling.** Exchange arguments are textbook. Specific precedents:
  - Sprecher, Hartmann and Drexl 1997: inefficient-mode dominance in multi-mode RCPSP;
  - Stürck 2017: mode deletion;
  - general_decomposition_method.md section 6.2.
- **Optimal instruction scheduling.** Dominance and safe pruning appear in:
  - Malik, McInnes and van Beek;
  - Heffernan and Wilken's superior subgraphs;
  - Shobaki et al.'s register-pressure-aware dominance (only 50.2 % of makespan-safe edges were
    also pressure-safe, which is why family 6 is on the checklist).

  See docs/research/optimal_instruction_scheduling_literature.md sections 1.4, 1.5 and 9.
- **Instruction selection.** Unison (TOPLAS 2019, arXiv:1804.02452) and Hjort Blindell's CP
  instruction selection keep one optimum through dominance and value-precedence breaking.
  Unison pins variables of inactive operations.
- **Superoptimisation-style equivalence.** Proving two programs equivalent with an SMT solver
  is the basis of the rewrites (R*), not of pruning.

**What may be distinctive (low confidence).** We have not found a published case that combines
all of the following:

1. Dominance among *encoding alternatives* produced by a compiler's instruction selection
   (constant materialisations, select paths, VALU-to-ALU shifts), where the alternatives feed
   one CP-SAT scheduling model with scratch liveness.
2. A dominance proved by SMT once per *class*: unbounded operand values and uninterpreted
   producer maps and cycles, against the model's actual row shapes.
3. A ledger that labels every restriction of the model D or H, so that "OPTIMAL" is always
   qualified by the H debts in force.

Searched:

- the two research documents above and their source lists;
- web searches for automated or SMT-verified dominance rules in scheduling and CP;
- web searches for dominance pruning of instruction-selection alternatives in integrated
  scheduling (Unison, Hjort Blindell, van Beek).

Lee and Zhong is the nearest. Each of the three items above has a precedent on its own. The
combination may be an application rather than a new technique, and we claim no more than that.
One honest result of doing it this way: the first prose dominance argument written for this
project's model (c3a4edaf) was wrong in a way a reviewer could easily miss (the zero word), and
the class proof found it in under a second.
