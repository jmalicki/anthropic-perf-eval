# Emission structure model: let a solver choose the kernel's structure

The benchmark observes final values. Builds and CP-SAT plan searches use this
contract by default. The [joint tree and XOR plan](#choosing-shallow-packets-and-the-root-xor) runs in **953 simulator cycles**.
The [matched dead-store experiment](#eliminating-dead-final-index-stores)
also measures the previous winner under both output contracts. Earlier full-output
measurements in this document can be reproduced with `--full-output`.

A small model decides how every group of 8 lanes fetches its tree node in every round
(gather, or one of three ways to select among cached nodes). It is calibrated against the real
emitter and predicts the op counts of every plan exactly. Its best plan has a capacity floor of
989 cycles against 1,049 for today's best flags. With the shaped greedy scheduler a plan from the
model runs in **1,104 cycles (1,106 on the simulator)** against 1,153 / 1,155 for today's best
flags. Every kernel here is proved equal to its SSA program, passes validation and is correct on
the unmodified upstream tests; every model plan also passes their speed thresholds (`--strict`).
The floor ignores time, so it is a good guide only while the scheduler can approach it. Here
every schedule lands 90 to 120 cycles above its floor, and two plans with the same floor can
differ by 100 cycles (section 5). Cutting vector work (section 6.1) takes it to **1,099** on the
simulator with the output unchanged (branch bits kept live), and **1,083** with `--values-only`
(indices not stored; the unmodified upstream tests pass). Estimated with the model, `vload` at
the 1-based index and subtree packets (phases 2 and 3) are worth only about 35 cycles of floor
on this structure: once loads stop binding, the vector work binds near 975 (section 6).

Superseded (2026-11): the cycle counts in the paragraph above are the first measurement, and
"today's best flags" and "current best plan" in sections 5 and 6 mean the best at that time.
With the load-tail greedy the same two plans run 1,039 / 1,041 (`flow90.json`) and
1,033 / 1,035 (`path_flow90.json`); see the next paragraph and section 10.0. With the
critical-path rewrites and `--greedy-justify 10` on top they run 1,033 / 1,035 (`flow90.json`)
and 1,012 / 1,014 (`path_flow90.json`), the best greedy-development
([CRITICAL_PATH.md](CRITICAL_PATH.md), PR #93). All of these keep the output unchanged and are
greedy-only development figures.

A closed loop between this model and the shaped greedy (section 10, Benders-style feedback with
no-goods, learned caps, and time-aware rows whose row form is argued (coupling proved) but
whose per-class table is only observed) **finds no plan better than the hand-made ones, also with the load-tail greedy**
(`--greedy-load-priority final-last --greedy-groups-in-flight 32 --greedy-stagger-cycles 9`,
section 10.0). With index bits, five loop plans tie `flow90.json` at 1,039 / 1,041 and nothing
goes below. With path bits, the best loop plan (under the cap `flow=0.92` learned on index bits)
runs 1,099 against 1,033 / 1,035 for `path_flow90.json`, which is itself a stage-1 plan (path
bits, cap `flow=0.9`). The 1,104 plateau is gone: 28 plans give 19 different cycle counts.
Among plans within 30 cycles of the best, no lower bound stage 1 computes ranks them (index
bits: floor Spearman rho -0.54, exact static bound -0.29, on plans the surrogates themselves
chose; section 10.0.3). The spread tracks how many vector ops the greedy moves to the ALU
(rho +0.93, measured after the build). That is a post-build diagnostic, not a cause: by the
identity V - s = 6T - I (#76) the unshifted vector work is set by the cycle count T and the
idle vector slots I together. On these schedules I is small and nearly constant (115 to 250
slots, all in the start-up and tail; #76), so a longer schedule leaves more vector work on the
VALU whatever made it longer; T alone would not imply it. How close stage 1 gets
depends on what picks among plans of equal floor, not on the floor: five index-bit plans share
the optimal floor 989 and run 1,067 to 1,414, so the floor alone is good to about 375 cycles;
the lateness tie-break picks the one at 1,073 (34 above the best) and the cap `flow=0.92` one at
1,039. With path bits the result depends on the cap: under `flow=0.92` stage 1 lands 66 above
the best, under `flow=0.9` the capped floor ranks `path_flow90.json` first among all 16 built
path plans.

Update (section 10, "Update"): the shift count follows from the cycle count, by an exact
identity. For slow plans: select resolution is a cause by bound only (with every select on
flow, probe A needs at least 1,050 cycles, the flow row); no removal evidence survives (the
1,054 with selects overflowing to the VALU was measured with the undercounting live-word
counter; with the counter fixed that build is over the budget, peak 1,761). Scratch is a cause
by removal on some path plans (path `flow90.json` 1,105 -> 1,046 scratch-relaxed; not
`path_flow90.json`, 1,033 -> 1,034). The mid-schedule flow queue is a hypothesis from
accounting (both interventions aimed at it made plans slower). A calibrated
greedy term (`--greedy-model`, heuristic) ranks index-bit plans in-sample (Spearman +0.71 near
the best against -0.54 for the floor; reproducible with `scripts/greedy_model_fit.py`), and
fails out of sample: the four plans stage 1 chose with it ran 20 to 42 cycles slower than
predicted. It finds no plan better than 1,039 / 1,033. These are greedy development
measurements; the PR #69 measurement (1,104 plateau) is kept in section 10 as history.

November 2026. Code: `scripts/emission_structure.py` (model, calibration, solve, measurement),
`solver/emission_plan.py` (plan format), `--emission-plan` (emitter). Skill:
`.cursor/skills/use-emission-structure/SKILL.md`. All numbers: 16 rounds, batch 256, height 10,
`--merge-hash-stages --index-form mirrored`, reproduced by the commands in section 9.

## 1. Two levels

| Level | Decides | Over | Tool |
|---|---|---|---|
| Structure (this model) | Which encoding each group uses for the tree access of each round | Op counts per engine; no time | CP-SAT over group counts, exact |
| Schedule (existing pipeline) | Cycle, engine and address of every op of the chosen emission | Dependencies, latency, slots, scratch | Greedy, then optionally CP-SAT |

The structure model's output is a plan file (`solver/emission_plan.py`), which
`generate_ssa_kernel.py --emission-plan PATH` emits and then schedules as usual.

## 2. Encodings

At depth `d` the node a lane needs is one of `2^d` nodes. Today's emitter has four ways to get
it, all plannable per round and per group:

| Encoding | Depths | What a group emits (relative to gathering, from the cost table, section 3) |
|---|---|---|
| `gather` | 1 to 10 | 1 vector address op (`(forest_p + L_d) - n`), 8 scalar loads, 1 XOR with the deferred hash constant |
| `bits` | 0 to 4 | `2^(d-1)` multiply_adds (leaf pairs), `2^(d-1) - 1` SelectChoices with a 2-op FMA form, bit extraction (2 per group at depth 3, 4 at depth 4) |
| `bits-flow` | 0 to 4 | As `bits`, but the leaf selects are SelectChoices with a 1-op FMA form, so all `2^d - 1` selects may go to flow |
| `mobius` | 0 to 4 | `2^d - 1` multiply_adds over Mobius coefficients, no flow |

The three bit-driven encodings come from `--cached-select` (PR #34, proofs R13 to R15).
`standard` (the default compare-and-select emission) is not plannable: each bit-driven encoding
needs fewer ops at every depth. Depth 0 is the shared root vector whatever the encoding, and depths
5 to 10 can only gather, so the choice is made in the 8 rounds at depths 1 to 4 (rounds 1 to 4
and 12 to 15).

Setup is paid once if any group uses it: the level's node loads and the node table XORed with
the hash constant (any bit-driven encoding at that level), the leaf-pair vectors (`bits`,
`bits-flow`), their `high` vectors (`bits-flow`), the Mobius coefficients (`mobius`), the level's
end-pointer constant (any `gather` at that depth) and the round's address base vector (any
`gather` in that round).

Mixing within a round is supported: `emit_round` calls each encoding's emitter once, over the
groups that use it, in the order of the first group using each. A plan that gives every group the
encoding the flags would give emits exactly the flags' SSA program
(`tests/test_emission_plan.py::test_plan_reproduces_flag_emission`), and without a plan nothing
changes (the 16-round default and `bits` builds are identical to before, op for op).

## 3. Counts from the emitter

An emission is summarised by ten counts (`emission_counts`, read from the scheduler JSON's SSA
ops after dead code elimination):

| Category | Ops | Engines it may use |
|---|---|---|
| `vec_fixed` | multiply_add, vbroadcast | VALU |
| `vec_shiftable` | other vector ops | VALU, or 8 scalar ALU slots |
| `alu` | scalar ALU ops | ALU |
| `load`, `store`, `flow` | fixed loads (`load`, `vload`), stores, flow ops other than selects | that engine |
| `select1` | SelectChoice whose FMA form is 1 multiply_add | 1 flow, or 1 VALU |
| `select2` | SelectChoice whose FMA form is SUB + multiply_add | 1 flow, or 1 fixed + 1 shiftable vector op |
| `const` / `const_alu` | ConstChoice without / with an ALU-derived form | load or flow add_imm (or 1 scalar ALU op) |

The scheduler JSON now records the FMA cost of each SelectChoice (`select_fma_vector_ops`) and
whether a ConstChoice has an ALU form (`const_alu_derivable`), so these are read, not inferred.

**Cost model.** Counts are linear in features of the plan (`plan_features`). The structure is
written by hand from reading the emitter. The coefficients are not:

| Feature | Value |
|---|---|
| `base` | 1 |
| `groups:d:e` | groups using bit-driven encoding `e` at depth `d`, over both visits (gathering groups are in `base`: per depth the counts sum to a constant) |
| `table:d`, `pairs:d`, `pairs_delta:d`, `pairs_high:d`, `mobius:d` | 1 if the level-`d` setup of section 2 is needed (`pairs_delta:d`: some group uses `bits`, whose multiply_add leaves need the pair deltas) |
| `gather_depth:d`, `gather_round:r` | 1 if some group gathers at depth `d` / in round `r` |
| `and:table:2+table:3`, ... (4 products) | the scalar constants 3 to 15 are derived from each other and feed the node addresses of levels 2, 3 and 4, so whether one survives dead code elimination is an OR over those levels; the products give the full multilinear form |

`calibrate` builds 144 design plans (each round and encoding alone, every subset of cached levels
with each encoding, pairs with Mobius, 40 random mixes) and solves for integer coefficients by
exact rational elimination. It raises if no exact fit exists. Without the 4 products there is
none (scalar ALU ops are not additive), which is how the coupling was found. `check` then builds
fresh random plans and compares every count:

| Shape | Design plans (exact) | Unseen random plans predicted exactly |
|---|---|---|
| 16 rounds, 32 groups | 144 | 30 of 30 |
| 16 rounds, 4 groups (the test) | 124 | 12 of 12, every run of `tests/test_emission_structure.py` |
| 16 rounds, 4 groups | 144 | 40 of 40 |

The cost table at 32 groups (`python -m scripts.emission_structure table`; empty = 0), default emission (`--cached-pair-high sum`), as calibrated:

| Feature | vec_fixed | vec_shiftable | alu | load | select1 | select2 | const | const_alu |
|---|---|---|---|---|---|---|---|---|
| base | 2,486 | 5,056 | 104 | 3,620 | | | 47 | 6 |
| groups:1:bits / bits-flow / mobius | 1 / 0 / 1 | -2 | | -8 | 0 / 1 / 0 | | | |
| groups:2:bits / bits-flow / mobius | 2 / 0 / 3 | -2 | | -8 | 0 / 2 / 0 | 1 / 1 / 0 | | |
| groups:3:bits / bits-flow / mobius | 4 / 0 / 7 | 0 | | -8 | 0 / 4 / 0 | 3 / 3 / 0 | | |
| groups:4:bits / bits-flow / mobius | 8 / 0 / 15 | 2 | | -8 | 0 / 8 / 0 | 7 / 7 / 0 | | |
| table:1 / 2 / 3 / 4 | 1 | | 4 / 11 / 27 / 53 | 2 / 4 / 8 / 16 | | | | |
| pairs:1 / 2 / 3 / 4 | 1 / 3 / 7 / 15 | | 1 / 2 / 4 / 8 | | | | | |
| pairs_delta:1 / 2 / 3 / 4 | | | | | | | | |
| pairs_high:1 / 2 / 3 / 4 | | 1 / 2 / 4 / 8 | | | | | | |
| mobius:1 / 2 / 3 / 4 | 1 / 3 / 7 / 15 | | 1 / 4 / 12 / 32 | | | | | |
| gather_round:r (each of 8) | 1 | | 1 | | | | | |
| gather_depth:3 / 4 | | | | | | | 0 / 1 | 1 / 0 |
| and:table:2+3, 2+4, 3+4, 2+3+4 | | | -3, -3, -5, +3 | | | | | |

`pairs_delta:d` (some group uses `bits` at depth `d`) is 0 here: by default every pair has its delta. With `--cached-pair-high broadcast` the pair rows and the bits-flow leaf selects change. These values are calibrated (`calibrate --cached-pair-high broadcast`, 144 plans, exact; `check --plans 20`, 20 of 20 predicted exactly; also exact at 4 groups):

| Feature (broadcast) | vec_fixed | alu | select1 | select2 |
|---|---|---|---|---|
| pairs:1 / 2 / 3 / 4 | 0 / 1 / 3 / 7 | | | |
| pairs_delta:1 / 2 / 3 / 4 | 1 / 2 / 4 / 8 | 1 / 2 / 4 / 8 | | |
| pairs_high:1 / 2 / 3 / 4 | 1 / 2 / 4 / 8 | | | |
| groups:1:bits-flow / groups:2:bits-flow | | | 0 / 0 | 1 / 3 |

`pairs_high:d` is a broadcast (vec_fixed) instead of a shiftable add. The bits-flow leaf selects move from `select1` to `select2`, because their FMA form subtracts `high - base` first.

Stores (64) and fixed flow ops (0) are constant. Reading it: a group that selects level 4 with
`bits-flow` instead of gathering saves 8 loads and costs 8 + 7 selects and 2 vector ops (bit
extraction 4, minus the gather's 2); the level-4 table costs 16 loads and 53 + 8 scalar ops once.

### 3.1 The same table by instantiation (no probe builds)

`python -m scripts.emission_structure derive` gets the table from one emission instead of 144
fits (`scheduler_rs/src/kernel_builder/transform/`, binding `derive_tree_access_cost_table`).
The canonical program (root from the shared vector, every other round gathering) is emitted
with every bit-driven alternative of every choice site built next to its gather by the
emitter's own per-group code, on operands a structural matcher binds (rule `tree-access`;
region tags only propose where to look). Then every op gets the condition under which dead
code elimination keeps it, an OR of (round, group, encoding) choices, which reduces to the
features above: shared tables to `table:d` / `pairs:d` / `pairs_delta:d` / `pairs_high:d` / `mobius:d`, gathers'
base vectors and level-end constants to `gather_round:r` / `gather_depth:d`, and ORs across
levels, by inclusion-exclusion, to the `and:table:*` products (the scalar constants 3 to 15
that address the cached nodes). Per-site differences to gathering give `groups:d:e` and are
checked to be the same at every site. Whether a constant is `const` or `const_alu` depends
on the constants created before it, so on emission order: every constant is checked to keep
its category whatever the lazily created level-end constants `L_d` (and its own position, for
those). Anything that does not reduce to the features is reported, never fitted. At 16 rounds the derived table equals the calibrated one entry for
entry with 4 and with 32 groups (`tests/test_emission_structure.py`, and `derive` against
`calibrate`); the Rust tests also compare its predictions with emitted programs directly.
Contexts it does not cover yet: the zero-based index (bits are matched only on the mirrored
index chain) and `--values-only` (dead index updates are per group, the `tail:*` features).

The apply pass (`transform::apply_tree_access_plan`) takes a plan and rewrites the same
instantiated program into the plan's program: readers of each site's value are rewired to the
chosen candidate, then dead code elimination. Three emitter-order effects are reproduced
explicitly so the result is the `--emission-plan` program op for op (up to VReg and op
numbering; Rust tests over 74 plans at 4 and 32 groups, and the greedy schedule is the same): a mixed round's
encodings in order of their first group; the level-end constant `L_d`, which the emitter
creates at its first live user: the first round that gathers at depth `d`, or, when no round
gathers there, the final mirrored index conversion if the last round leaves the indices at
depth `d` (e.g. 15 rounds at height 10 and `L_4`; tested at that shape), with its ALU-derived
alternatives recomputed there; and the broadcast of a level's first table entry, shared by leaf pairs and
Mobius coefficients, which the emitter creates with the coefficients when no pair is used.
It is requested with `--transform tree-access --transform-plan PATH` (the kernel builder
then emits the instantiated program and the transform pass selects; restrictions and parity
results in [TRANSFORM_PIPELINE_AS_BUILT.md](TRANSFORM_PIPELINE_AS_BUILT.md), "Tree access").

## 4. The objective: the capacity floor with choices resolved

`choice_floor(counts)` is the smallest integer `T` such that some resolution of every choice fits
in `T` cycles:

```
loads + consts left on load                  <= 2T     stores <= 2T
flow + selects on flow + consts on flow      <= T
vector ops - s                               <= 6T     (s shiftable vector ops run as 8 scalar ops)
scalar ops + consts on the ALU + 8s          <= 12T
```

Taking 2-op selects to flow first is never worse, and only the consts that do not fit on the load
engine leave it, so the search is exact; it is checked against brute force over every resolution
(`test_choice_floor_matches_brute_force`). The CP-SAT model in `solve_plan` states the same
constraints over the plan variables (groups per round and encoding, booleans for the setup
features and products) and minimises `T`. The model is small (8 rounds x 4 encodings) and solves
to proven optimality in about a second.

Differences from `scripts/schedule_report.py`'s floor: that one keeps each choice as the scheduler
resolved it. The greedy puts every ConstChoice it can on load (2,124 loads for `bits` against the
2,098 fixed), so its floor is 1,062 where the choice floor is 1,049. Both are reported.

**What the model ignores.** Dependencies and latency (a select tree and the hash chain are
serial), the shape of the schedule (no load can run before a group reaches a gathered level, and
the last rounds are the schedule's tail), scratch (the bit-driven encodings keep tables live) and
the scheduler's own choices (the greedy does not balance selects between flow and the vector ALU).

**Why the floor is still a useful proxy.** Near saturation a schedule cannot be shorter than the
floor, and a good one is not much longer: the public 880-cycle kernel lands 7 above its floor
(docs/BOUND_GAP_ANALYSIS.md section 5). Here the gap is larger (section 5), so two tie-breaks
and an optional cap steer the choice among plans with similar floors:

| Rule | Why |
|---|---|
| Fewest encodings mixed into one round | Simpler plans. Never changed a result here |
| Select work at the earliest visit of a level (`lateness`: rounds weighted by the groups that select instead of gathering) | Round 15 is the schedule's tail: nothing after it can overlap its select trees. Measured: the same floor with level 4 cached in round 15 instead of round 4 costs 30 to 100 greedy cycles |
| `--max-util flow=F` (optional): use at most a fraction F of an engine's capacity | The floor-optimal plan saturates loads and flow together, and the greedy cannot pack both. The cap minimises `T` under the cap and reports the plan's own floor too |

## 5. Results

Shaped greedy (`--greedy-barriers none --greedy-priority wavefront --greedy-split-shift
--pressure-inflation-threshold 0.95`). "Predicted floor" is `choice_floor` of the model's counts,
"emitted floor" the same of the built kernel's counts, "scheduled floor" `schedule_report`'s floor
with the scheduler's own resolution (binding engine in brackets). Every row: counts predicted
exactly, PROVED (dataflow replay), PASSED (values and indices), and correct on the unmodified
upstream tests (`./scripts/check_upstream.sh`). Every row also passes the upstream speed
thresholds (`--strict`) except `bits-flow` with level 4 on both visits, at 1,700 cycles.

| Structure | Predicted floor | Emitted floor | Scheduled floor | Cycles (sched / sim) | Peak live |
|---|---|---|---|---|---|
| flags `--cached-select bits` (today's best) | 1,049 | 1,049 | 1,062 (load) | 1,153 / 1,155 | 771 |
| flags `bits-flow` | 1,049 | 1,049 | 1,067 (load) | 1,160 / 1,162 | 771 |
| flags `mobius` | 1,071 | 1,071 | 1,071 (ALUs) | 1,154 / 1,156 | 771 |
| flags `bits`, level 4 after the wrap | 1,082 | 1,082 | 1,082 (ALUs) | 1,138 / 1,140 | 915 |
| flags `bits-flow`, level 4 after the wrap | 1,013 | 1,013 | 1,204 (flow) | 1,257 / 1,259 | 1,035 |
| flags `bits`, level 4 on both visits | 1,124 | 1,124 | 1,124 (ALUs) | 1,171 / 1,173 | 930 |
| flags `bits-flow`, level 4 on both visits | 1,077 | 1,077 | 1,685 (flow) | 1,698 / 1,700 | 1,043 |
| model, floor-optimal (`docs/emission_plans/floor_optimal.json`) | **989** | 989 | 1,007 (load) | 1,125 / 1,127 | 1,027 |
| model, `--max-util flow=0.9` (`docs/emission_plans/flow90.json`) | 997 | 997 | 1,014 (load) | **1,104 / 1,106** | 1,049 |

The two model plans:

| Plan | Rounds 0 to 3 | Round 4 | Rounds 11 to 14 | Round 15 |
|---|---|---|---|---|
| floor-optimal | bits, then bits-flow x3 | 15 gather + 17 bits-flow | bits, then bits-flow x3 | gather |
| flow 0.9 | bits x2, bits-flow x2 | 17 gather + 15 bits-flow | bits x2, bits-flow x2 | gather |

Both cache level 4 in only some groups of one visit, the per-group mix that design C1 of
docs/BOUND_GAP_ANALYSIS.md section 5 predicted.

Sweep of the flow cap (`sweep`, same scheduler flags; all rows PROVED and PASSED, the
tie-break rows also upstream `--strict`). Simulator cycles:

| Cap | none | flow 0.95 | 0.9 | 0.85 | 0.8 | 0.7 | 0.6 | 0.5 | load 0.97 | load 0.95 + flow 0.8 |
|---|---|---|---|---|---|---|---|---|---|---|
| Plan floor | 989 | 993 | 997 | 1,001 | 1,005 | 1,013 | 1,021 | 1,029 | 996 | 1,018 |
| With the lateness tie-break | 1,127 | 1,118 | **1,106** | 1,119 | 1,122 | 1,125 | 1,130 | | | 1,108 |
| Without it (`--no-lateness`) | 1,127 | | 1,106 | | 1,120 | 1,125 | 1,158 | 1,155 | 1,212 | 1,108 |

Without the tie-break the solver is free to put the level-4 selects in round 15 instead of
round 4 (same floor): the flow 0.6, 0.5 and load 0.97 plans do so and lose 30 to 100 cycles.

Floor against cycles for every build above (`scatter`; dashed: cycles = floor):

![Simulator cycles against the emitted floor](emission_plans/floor_vs_cycles.svg)

The flag configurations spread along the floor axis with cycles barely moving (1,140 to 1,175,
outliers where the greedy puts every select on flow); the model's plans sit 60 floor cycles
lower and 30 to 50 cycles faster, about 100 to 140 above their floors.

What the numbers say:

- **The model is exact on counts and floors**: predicted = emitted in every build (several hundred
  plans across calibration, checks and these tables).
- **It finds better structures than the flags**: the floor falls from 1,049 to 989 (-60), and
  cycles from 1,153 to 1,104 (-49). The flag combination `bits` + level 4 after the wrap, which
  docs/EMISSION_ABLATION.md measured only with the default greedy (2,357 cycles), already gives
  1,138 here. The model's plan is 34 better still.
- **The floor ranks plans only roughly once loads bind**: plans with floors 989 to 1,021 all land
  at 1,104 to 1,128, and the order is not the floor's order. Before the lateness tie-break, plans
  with the same floors put the level-4 selects in round 15 and ran at 1,153 to 1,212.
- **The gap is the scheduler's**: 91 above the floor for `bits`, 107 for the best plan. The greedy
  resolution alone accounts for 13 to 17 (consts on load: "scheduled floor" against "emitted
  floor").

**Where the gap goes** (`scripts.schedule_report` on the 1,104-cycle schedule of `flow90.json`;
see docs/GREEDY_SHAPE_ABLATION.md section 11: shifting toward the floor's split does not shorten
the schedule (PR #76: the shift count follows the schedule's length), and retuning the window and
stagger plus `--greedy-load-priority final-last` takes this plan to 1,039 cycles with the greedy):
the vector ALU is 100% busy from cycle 111 to about 994 and the loads nearly so, but the greedy
ran only 1,039 vector ops as 8 scalar ops, while the floor's balance needs about 1,465. The scalar
ALU is 64% used. The vector ALU's own term is then 6,387 / 6 = 1,065, only 39 below the schedule.
So most of the gap is the greedy's VALU-to-ALU shifting (roughly 50 to 70 cycles), and the rest is
ramp-up and tail (the first and last tenth run at 72% to 93% on the vector ALU, 47% to 75% on loads).
This is recorded to keep the gap measured; scheduler work is out of scope here.

CP-SAT on the best plan: section 5.1.

### 5.1 CP-SAT

One 16-round run on `flow90.json` with the shaped flags and `--cpsat-deterministic-time 300`
(wall-clock backstop 7,200 s, on a shared and heavily loaded machine): **1,132 schedule / 1,134
simulator cycles**, PROVED and PASSED, best bound 1,000. It stopped on the wall-clock backstop
after 172 of the 300 deterministic-time units, so it is not reproducible, and it did not improve
its warm start. That warm start is worse than the greedy's own 1,104 because the greedy split
shift is not used when CP-SAT follows the greedy. CP-SAT at 3 rounds through the same emission
paths is covered by docs/EMISSION_ABLATION.md section 3.4. This run predates the changes of
#79, #84 and #92 to the CP-SAT model, the default tightening and the per-section scratch
check; it has not been re-measured.

## 6. Phases 2 and 3: what the model says they are worth

The model takes new encodings as rows of the cost table once the emitter has them. Before
building one, `--what-if` gives an uncalibrated estimate with hand-adjusted coefficients:

| What-if (not calibrated) | Floor-optimal plan | Binds |
|---|---|---|
| Today's encodings (calibrated) | 989 | loads |
| `gather-without-address-op`: every gather loses its vector address op, as `vload` at the 1-based index would (phase 2) | 971 | loads and ALUs |
| `packets-5`: levels 5+6 from one per-lane `vload` of a 3-word packet (phase 3, one pair) | 981 | ALUs |
| `packets-5-7`: levels 5+6 and 7+8 | 996 | ALUs |
| `packets-5-7-9`: levels 5 to 10 | 1,054 | ALUs |
| phase 2 + `packets-5` (the packet estimate removes the address ops again, so about 8 too low) | 947 | ALUs |

The packet estimate per group and level pair (`what_if_packets`): 8 loads instead of 16; one
multiply_add for the packet address instead of 2 address ops and 2 constant XORs; 8 scalar copies
of the node word into the group vector and 16 scalar ops for the child (`left + bit * diff`).
Setup per pair at level L: `3 * 2^L / 8` vloads and vector XORs, `2^L` scalar subtracts, and
`3 * 2^L` scalar stores with their address adds, on the otherwise idle store engine. The setup
grows as `2^L`, which is why deeper pairs make it worse.

**Why packets pay little here.** As soon as loads stop binding, the ALUs do. The best plan's
7,452 vector-op equivalents are 14.55 per group-round:

| Phase | Vector-op equivalents | Per group-round |
|---|---|---|
| Hash | 5,120 | 10.00 |
| Branch bit and index update | 896 | 1.75 |
| Tree access (addresses, constant XOR, selects not on flow, bit extraction) | 743 | 1.45 |
| Node XOR | 512 | 1.00 |
| Setup, input and output | 181 | 0.35 |

That alone is a floor of about 975 whatever the load count. The public 880-cycle kernel does
all of its non-hash work in 2.58 per group-round (docs/BOUND_GAP_ANALYSIS.md section 3); here it
is 4.55. That difference (about 1,000 equivalents, 135 cycles) is the larger part of its
advantage, so a packet encoding pays only together with cheaper index, address and XOR work.
Phase 2 and phase 3 together are worth about 35 cycles of floor on this structure, less than the
scheduler's 107-cycle gap on the current best plan.

Leads from the leaderboard research, to verify:

| Lead | Mechanism | In this model |
|---|---|---|
| 899 cycles | 3-word two-level packets, 6 loads per lane, no address add | The `packets-*` what-ifs above; with this structure's vector work it does not reach the load floor |
| 913 cycles | Per-lane `jump_indirect` dispatch reading depth-4 nodes from scratch: rounds 4 and 15 need no gathers | Needs control flow in a straight-line scheduled kernel, which the pipeline does not have |
| 982 cycles | Level-4 caching for a searched subset of groups | What this model does (section 5) |
| Estimate | 899-style packets for levels 4 to 7: about -480 loads, load floor about 822 | The load floor falls, but the ALUs bind near 975 first |

### 6.1 Cutting vector work (the direction taken)

The user chose to cut vector work rather than build packets or work on the scheduler. Four
candidates, cheapest to verify first:

| Candidate | Result | Evidence |
|---|---|---|
| Address-free gather by `vload` at a pointer-form index (phase 2) | **Impossible at the same op count.** A `vload` at `p = idx + F` leaves `tree[idx]` in a fixed word for any `F = forest_p - w`, but the true branch bit is `1 - (lazy & 1)`, so the update `p' = 2p + bit + 1 - F` needs one op giving `(2 - F) - (v & 1)`. No single ISA op with a constant does, for any `F` from 1 to 8 and either operand order. The update stays 3 ops, which costs the address op back in every round | Z3, `scripts/analyze_bound_gap.py --z3` ("NO SUCH OP") |
| Fold the node XOR into hash stage 0 | **No fold exists.** It would need `(x ^ y) * 4097 + C0` to be affine in the value `x` and the node `y`; no constants make it so | Z3, same script ("NO SUCH FOLD") |
| Skip index updates nothing reads | Only with `--values-only`: otherwise the final index store reads the whole chain. With it, a group's updates after its last index read are dead, and which ones depends on the group's own gather/select pattern over rounds 12 to 15, so the cost model gains `tail:<pattern>` features (exact: 144 design plans and every unseen plan) | `tests/test_emission_structure.py::test_values_only_tail_patterns_make_the_fit_exact` |
| Branch bits kept live instead of extracted (`--select-bit-source path`) | No bit-extraction ops at depths 3 and 4. Fits the scratch budget under the wavefront for the solved plans; some calibration plans do not build and are skipped | Calibration notes; the rows below |

`--values-only` changes the output (indices not stored) and is allowed in recorded results when
the unmodified upstream tests pass; every values-only number below says so.

Solved and measured (shaped greedy; every row counts predicted exactly, PROVED, PASSED, and
`./scripts/check_upstream.sh --strict` passes; values-only rows are validated on values only):

| Context | Cap | Plan floor | Cycles (sched / sim) | Level-4 selects |
|---|---|---|---|---|
| merge + mirrored (section 5) | flow 0.9 | 997 | 1,104 / 1,106 | round 4, 15 groups |
| + `--select-bit-source path` | none | 973 | 1,107 / 1,109 | round 4, 21 groups |
| + `--select-bit-source path` | **flow 0.9** | 980 | **1,097 / 1,099** | round 4, 20 groups |
| + `--select-bit-source path` | flow 0.8 | 989 | 1,103 / 1,105 | round 4, 17 groups |
| + `--values-only` (values only) | none | 980 | 1,200 / 1,202 | round 15, 20 groups |
| + `--values-only` (values only) | flow 0.9 | 985 | 1,196 / 1,198 | round 15, 18 groups |
| + `--values-only` (values only) | flow 0.8 | 995 | 1,137 / 1,139 | round 15, 16 groups |
| + both (values only) | none | 957 | 1,157 / 1,159 | round 15, 25 groups |
| + both (values only) | flow 0.9 | 965 | 1,107 / 1,109 | round 15, 23 groups |
| + both (values only) | flow 0.8 | 973 | 1,112 / 1,114 | round 15, 21 groups |
| + `--values-only`, `--fix 15=gather` (values only) | none | 981 | 1,120 / 1,122 | round 4, 19 groups |
| + `--values-only`, `--fix 15=gather` (values only) | flow 0.9 | 989 | 1,095 / 1,097 | round 4, 17 groups |
| + `--values-only`, `--fix 15=gather` (values only) | flow 0.8 | 997 | 1,109 / 1,111 | round 4, 15 groups |
| + both, `--fix 15=gather` (values only) | none | 964 | 1,086 / 1,088 | round 4, 24 groups |
| + both, `--fix 15=gather` (values only) | **flow 0.9** | 969 | **1,081 / 1,083** | round 4, 22 groups |
| + both, `--fix 15=gather` (values only) | flow 0.8 | 977 | 1,084 / 1,086 | round 4, 20 groups |

What this says:

- Path bits are worth 7 cycles measured (1,106 to 1,099) and 9 to 16 of floor, with the output
  unchanged.
- Values-only lowers the floor (989 to 980 alone, 957 with path bits) but the measured cycles get
  worse, because it makes level-4 selects in round 15 cheaper in ops: a group that selects there
  needs no index update in rounds 14 and 15. The floor then prefers round 15, the schedule's tail,
  and the lateness tie-break never applies (the floors differ). This is the model's known limit
  (section 7) showing up in the opposite direction: an op-count saving that costs time.
- Keeping the last round free of select work (`--fix 15=gather`, a constraint on the plan rather
  than a tie-break) recovers it: values-only with path bits reaches **1,081 / 1,083** (floor 969),
  values-only alone 1,095 / 1,097. Under every cap, the fixed plans beat the unfixed ones by 15 to
  100 cycles.
- Best plans, both checked in: `docs/emission_plans/path_flow90.json` (output unchanged, 1,099 on
  the simulator) and `docs/emission_plans/values_only_path_fix15_flow90.json` (values only, 1,083).
- Note (2026-11): no later measurement of the values-only plan is recorded in the docs (none
  with the load-tail greedy flags, the critical-path rewrites or `--greedy-justify`). The
  output-unchanged plan has since reached 1,014 on the simulator
  ([CRITICAL_PATH.md](CRITICAL_PATH.md)), below this values-only figure.


## 7. Limits

| Limit | Consequence | Mitigation here |
|---|---|---|
| No time: the floor counts slots, not when work can run | Plans with equal floors schedule up to 100 cycles apart; the floor ranks plans only roughly once loads bind | Measure every candidate; `sweep` over caps |
| Symmetric between visits of a level | Cannot tell round 4 from round 15, though round 15 is the tail | Lateness tie-break (select work at the earliest visit), a heuristic justified by the measurements above, not part of the floor |
| No scheduler model | The greedy keeps consts on load and does not balance selects between flow and the vector ALU | `--max-util` headroom on flow; report the scheduled floor beside the emitted one |
| Cost model structure is hand-written | A new encoding with new shared resources needs new features | `calibrate` fails loudly on any inexact fit; `check` on unseen plans |
| Group assignment within a round | Contiguous runs in a fixed order | Not explored |

## 8. What was not verified

| Item | State |
|---|---|
| CP-SAT at 16 rounds on the model's plans | See section 5.1 |
| Which groups get which encoding within a round | The plan gives each encoding a contiguous run of groups in a fixed order; other assignments (e.g. interleaved with the wavefront's stagger) were not tried |
| `--values-only`, the zero-based index, `--select-bit-source path` | Supported as contexts (separate calibration); not measured here. The zero-based form is covered by a PROVED and PASSED test |
| Calibration at other shapes than 16 rounds with 4 and 32 groups | Not run |
| The what-if of section 6 | An estimate by construction; no emitter exists for it yet |

## 9. Reproduction

```bash
./scripts/build_scheduler_rs.sh --release
M="uv run python -m scripts.emission_structure"
$M calibrate                                   # 144 builds, about 2 minutes; exact or an error
$M check --plans 30 --seed 99                  # unseen random plans: predicted == emitted
$M table                                       # section 3
$M predict                                     # floors of the flag configurations
$M solve --out docs/emission_plans/floor_optimal.json
$M solve --max-util flow=0.9 --out docs/emission_plans/flow90.json
$M measure --shaped --upstream --plan bits --plan bits-flow --plan mobius --plan bits+depth4-after-wrap \
  --plan bits-flow+depth4-after-wrap --plan bits+depth4 --plan bits-flow+depth4 \
  --plan docs/emission_plans/floor_optimal.json \
  --plan docs/emission_plans/flow90.json                                       # section 5, first table
$M sweep --shaped --upstream --max-util none --max-util flow=0.95 --max-util flow=0.9 --max-util flow=0.85 \
  --max-util flow=0.8 --max-util flow=0.7 --max-util flow=0.6 --max-util load=0.95,flow=0.8 --json sweep.json
$M sweep --shaped --no-lateness --max-util none --max-util flow=0.9 --max-util flow=0.8 --max-util flow=0.7 \
  --max-util flow=0.6 --max-util flow=0.5 --max-util load=0.97 --max-util load=0.95,flow=0.8 --json nolate.json
$M measure --shaped --json flags.json --plan bits --plan bits-flow --plan mobius --plan bits+depth4-after-wrap \
  --plan bits-flow+depth4-after-wrap --plan bits+depth4 --plan bits-flow+depth4
$M scatter --input "flag configurations=flags.json" --input "model plans=sweep.json" \
  --input "model plans, no lateness tie-break=nolate.json" --out docs/emission_plans/floor_vs_cycles.svg
$M sweep --shaped --upstream --select-bit-source path --max-util none --max-util flow=0.9 \
  --max-util flow=0.8                                                         # section 6.1
$M sweep --shaped --upstream --values-only --select-bit-source path --fix 15=gather --max-util none \
  --max-util flow=0.9 --max-util flow=0.8                                     # (also without --fix,
                                                                              # and without path)
uv run --extra verify python scripts/analyze_bound_gap.py --z3 --json sched.json  # the two Z3 negatives
$M solve --what-if gather-without-address-op                                 # section 6, also packets-5,
                                                                              # packets-5-7, packets-5-7-9

# One plan by hand
uv run generate_ssa_kernel.py --rounds 16 --use-greedy --validate --merge-hash-stages --index-form mirrored \
  --emission-plan docs/emission_plans/flow90.json \
  --greedy-barriers none --greedy-priority wavefront --greedy-split-shift --pressure-inflation-threshold 0.95
```

## 10. Closing the loop: stage 1 driven by measured schedules

**Conclusion (negative, re-measured with the load-tail greedy; section 10.0).** With the greedy
that closes the load tail (PR #73), the loop still finds no plan better than the hand-made ones
under identical flags. Index bits: best 1,039 / 1,041, a tie between `flow90.json` and five loop
plans. Path bits: best loop plan 1,099 / 1,101 against 1,033 / 1,035 for `path_flow90.json`.
The 1,104 plateau of PR #69 is gone: 28 index-bit plans give 19 different cycle counts.
Stage 1 still cannot rank plans near the optimum. Among the 13 plans within 30 cycles of the
best, the floor has Spearman rho -0.54, the floor with window rows -0.29, and the exact static
bound -0.29. A quantity measured after the build tracks them: the vector work the greedy
leaves on the VALU after its own shifts (rho +0.93, Pearson +0.96). It is a post-build
diagnostic, not a cause: by the identity V - s = 6T - I (#76; vector ops, shifts, cycles, idle
vector slots) the unshifted vector work is 6T - I, so it depends on the idle slots as well as
on the length (T = 100, I = 0 and T = 101, I = 6 both give 600). With I small and nearly
constant across these schedules (115 to 250 slots, start-up and tail only), a schedule that is
longer for any reason leaves more vector work on the VALU.
Stage 1 assumes the best VALU/ALU split. Resolution, index bits: the floor alone does not resolve plans.
Five built plans share the optimal floor 989 and run 1,067, 1,072, 1,073, 1,073 and 1,414, so
the floor is good to about 375 cycles. What stage 1 returns among them is set by its tie-break:
the lateness tie-break returns the plan at 1,073, 34 above the best, and the cap `flow=0.92`
(learned on these builds) one at 1,039. Path bits: the result depends on the cap. Under
`flow=0.92`, learned on index bits, every stage-1 plan prefers `bits-flow` for the round-4
selects (a floor 3 cycles lower), which costs 68 cycles, and the best runs 1,099, 66 above
`path_flow90.json`. Under `flow=0.9` the capped floor is 980 for `path_flow90.json` and at
least 981 for each of the other 15 built path plans, and `solve --select-bit-source path
--max-util flow=0.9` returns `path_flow90.json` itself (checked: same rows). So with path bits
stage 1 finds the best plan under one hand-set cap and misses it by 66 under the learned one;
which cap generalises is not known from 16 builds. Scratch did not fail any of 44 builds.
Path-bit plans run within 31 words of the budget, and no plan-level proxy predicts the peak
(section 10.0.4).

**Update: the shift count is a symptom, and a greedy term for stage 1 (heuristic)**
(docs/GREEDY_SHAPE_ABLATION.md section 12). "VALU cycles left after the greedy's shifts"
ranks plans because of an identity, not a mechanism. Vector ops left = 6 x cycles - idle
vector slots, and the vector ALU is busy in every steady-state cycle. So, with the same vector
work and the same idle vector slots, a schedule that is longer for any reason shifts fewer ops
(shifts = V - 6T + idle: more idle slots can offset more cycles).

For `flow90.json`, 32 of its 42 cycles above the floor are needed by any schedule of that
emission (static bound 1,029); 10 are the gap above the static bound (an upper bound on scheduling loss: the bound is a lower bound, not the optimum). Its 158 shifts "missing" against the
floor's split are a consequence: at 1,029 cycles with the same idle vector slots only 1,367
shifts fit, but a schedule with more idle slots could shift more, so that count is conditional,
not a bound. What is known about slower plans, labelled removal (an A/B build) or accounting
(a decomposition of one schedule):

- The greedy runs every SelectChoice on the one flow slot. With path bits, round-4 `bits-flow`
  is flow-bound at 1,050 or more for any schedule that keeps every select on flow (bound on
  the run's encodings). Removal: letting selects overflow to the vector ALU gave 1,101 -> 1,054,
  but with a live-word counter that undercounted multiply-add selects; with it fixed, that
  build exceeds the scratch budget.
- Index bits, `bits-flow` instead of `bits` in round 1: removal, 14 cycles (1,039 -> 1,053),
  not scratch (scratch-relaxed leaves 1,053). That a longer mid-schedule flow queue delays late
  groups into the load stream is a hypothesis from accounting; both interventions aimed at the
  queue made the plan slower (1,074, 1,067).
- The scratch budget: removal (analysis only), path `flow90.json` runs 1,046 scratch-relaxed
  against 1,105.

No valid bound ranks the plans near the optimum. Stage 1 therefore gets a calibrated
heuristic of the greedy's cycles: `solve_plan(greedy_model={})` / `solve --greedy-model`,
`max(floor + 32, loads/2 + 19 + 0.75 * max(0, selects + flow ops - 900))`, grid-fitted on the
24 index-bit loop builds under 1,200 cycles. Data and every number below:
`docs/emission_plans/greedy_model_data.json`, `uv run python -m scripts.greedy_model_fit
--check` (`tests/test_greedy_model_fit.py`).

- In-sample it ranks index-bit plans: Spearman +0.95 over 28, +0.71 within 30 cycles of the
  best (a subset selected on the outcome), where the floor gives -0.54. Refitting the constants
  leave-one-out gives MAE 6.2 cycles and Spearman +0.96, but the form was chosen on the same
  plans, so this is not out-of-sample evidence.
- It does not rank path-bit plans (+0.05); many of them run at the scratch ceiling, which it does
  not model (not all: `path_flow90.json` is not scratch-bound, 1,033 against 1,034 relaxed).
- Out of sample it fails: the four plans stage 1 chose with it ran 20 to 42 cycles slower
  than predicted (index 1,051 and 1,058, predicted 1,030; path 1,053 and 1,054, predicted 1,011
  and 1,034). Its path plan (1,053) still beats the best earlier loop plan under the learned
  cap (1,099).
- It finds nothing below 1,039 / 1,041 (index) or 1,033 / 1,035 (path).

The `bits` / `bits-flow` choice is only partly a select-resolution choice for this greedy.
Resolution recovered 47 of the 68 round-4 cycles with the undercounting counter and does not
fit the budget with the fixed one; no resolution rule tried wins everywhere. So it stays a
stage-1 choice for now.

The rest of this section, from "History" on, is the PR #69 measurement with the shaped greedy
before the load-tail flags. Its plateau and its conclusion are superseded by section 10.0.

### 10.0 Re-measurement with the load-tail greedy (current)

All numbers: 16 rounds, 32 groups, `--merge-hash-stages --index-form mirrored`, the shaped
greedy flags of section 10 plus `--greedy-load-priority final-last --greedy-groups-in-flight 32
--greedy-stagger-cycles 9` (`loop run --load-tail`; the flags are stored in the state file and a
state refuses others). These are development measurements with the greedy, not recorded
benchmark results. Every build: counts predicted exactly, PROVED (dataflow replay) and PASSED
(`--validate`). Both best kernels (1,041 and 1,035 on the simulator) pass
`./scripts/check_upstream.sh --strict`. Budget: 44 sixteen-round builds, one at a time, greedy
only (28 with index bits, 16 with `--select-bit-source path`). Every point and trace:
`docs/emission_plans/loop_report_load_tail.json`.

#### 10.0.1 Best plans under identical flags

| Bit source | Best from the loop (sched / sim) | Hand-made reference (sched / sim) | Static head/tail bound of the reference |
|---|---|---|---|
| index | **1,039 / 1,041**, five loop plans (tie) | `flow90.json` 1,039 / 1,041 | 1,029 |
| path | 1,099 / 1,101 | `path_flow90.json` **1,033 / 1,035** | 1,009 |

No plan is checked in: none beats the references.

Index bits, per mode (seeds: `gather`, three flag plans, `floor_optimal.json`, `flow90.json`):

| Mode | Builds | Cycles (sched) | Before the load-tail flags (PR #69) |
|---|---|---|---|
| seeds | 6 | flow90 1,039; floor_optimal 1,073; flag plans 1,158 / 1,249 / 1,696; gather 1,836 | 1,104; 1,125; 1,171 / 1,263 / 1,698; 1,850 |
| (a) no-goods on the floor | 4 | 1,067, 1,072, 1,073, 1,414 | 1,125 to 1,210 |
| (b) caps, rule `saturated` | 4 | 1,063 best (caps valu 0.96) | 1,118 |
| (b) caps, rule `underfilled` | 3 | **1,039** at iteration 2 (learned `flow=0.92`), ties | 1,104, ties |
| (a) under `flow=0.92` | 8 | 1,039 (x3), 1,053, 1,056 (x2), 1,063, 1,071 | 1,104 (x2) to 1,125 |
| (c) window rows | 3 | 1,107 to 1,131 | 1,127 to 1,150 |

The six plans at 1,039: `flow90.json`; `r0 bits; r1 mobius; r2-3 bits-flow; r4 gather x16 +
bits-flow x16; r11 bits; r12 mobius; r13-14 bits-flow` and its x17 / x15 variant; `r0-1 bits; r2-3
bits-flow; r4 x16 / x16; r11-12 bits; r13-14 bits-flow`; and the two that mix `bits` and `mobius`
in rounds 1 and 12 (gather in rounds 5 to 10 and 15 everywhere). In each of them rounds 1 and 12
(depth 1) use `bits` or `mobius`. Every index-bit plan that uses `bits-flow` in round 1 or
round 12 is slower (1,053 or more).

Path bits (seeds `path_flow90.json`, `flow90.json`, `floor_optimal.json`; then caps `underfilled`
and no-goods under `flow=0.92`; three hand probes around `path_flow90.json` that change only
round 4):

| Plan | Floor (path table) | Cycles (sched / sim) | Peak live |
|---|---|---|---|
| `path_flow90.json` (r4 gather x12 + bits x20) | 980 | **1,033 / 1,035** | 1,465 |
| probe: r4 gather x13 + bits x19 | 981 | 1,036 / 1,038 | 1,473 |
| probe: r4 gather x11 + bits x21 | 980 | 1,039 / 1,041 | 1,449 |
| probe: r4 gather x12 + **bits-flow** x20 | **977** | 1,101 / 1,103 | 1,481 |
| best loop plan (no-goods under `flow=0.92`) | 977 | 1,099 / 1,101 | 1,505 |
| floor-optimal under the path table (caps iteration 0) | 973 | 1,142 / 1,144 | 1,505 |
| other loop plans (8) | 974 to 993 | 1,104 to 1,305 | 1,497 to 1,505 |
| `flow90.json`, `floor_optimal.json` built with path bits | 997, 989 | 1,105, 1,098 | 1,489 |

Under path bits the round-4 encoding alone is worth 68 cycles. Stage 1 prefers `bits-flow` there
because its floor is 3 cycles lower, so no loop mode reaches the region of `path_flow90.json`.

#### 10.0.2 Is the plateau gone?

The 1,104 plateau is gone. With index bits the 28 plans give 19 different cycle counts: 1,039
(x6), 1,053, 1,056 (x2), 1,063 (x3), 1,067, 1,071, 1,072, 1,073 (x2), 1,082, 1,085, 1,103,
1,107, 1,128, 1,131, then the seeds and one bad no-good plan (1,158 to 1,836). With path bits, 16
plans give 14 counts from 1,033 to 1,305.

There is a smaller tie at 1,039, and it has a cause. The cycles follow the vector work the greedy
leaves on the VALU after shifting, not the plan's floor. For the six plans at 1,039 the greedy
shifts 1,307 to 1,309 ops, which leaves 6,119 or 6,120 vector ops, i.e. 1,020 VALU cycles; 1,020
plus 19 cycles of start-up and tail gives 1,039 (as PR #73 found for `flow90.json`). Plans that
use `bits-flow` in a depth-1 round have the same or a lower floor, but the greedy shifts only
1,120 to 1,271 ops there, with ALU steady-state use 74% to 85% instead of 91%. Over the 13
index-bit plans within 30 cycles of the best, cycles = ceil(VALU ops left / 6) + 19 to 32
(Pearson +0.96). Why the greedy shifts less when depth-1 rounds use flow selects is not
verified.

#### 10.0.3 Surrogate quality

"Loop plans" excludes seeds and probes. "Near" is every valid build within 30 cycles of the best.
The last row is a post-build diagnostic, not something stage 1 can compute.

| Surrogate | Index, all (28) P / S | Index, loop (22) P / S | Index, near (13) P / S | Path, all (16) P / S | Path, loop (10) P / S |
|---|---|---|---|---|---|
| floor (`choice_floor`) | +0.76 / +0.24 | -0.05 / -0.09 | +0.10 / **-0.54** | -0.05 / -0.47 | +0.11 / -0.34 |
| floor + window rows | +0.74 / -0.06 | -0.12 / -0.65 | +0.15 / -0.29 | -0.60 / -0.52 | -0.81 / -0.83 |
| capped floor, learned `flow=0.92` | +0.77 / +0.79 | +0.08 / **+0.71** | +0.32 / +0.19 | +0.19 / -0.12 | +0.35 / +0.35 |
| capped floor, `flow=0.9` | +0.77 / +0.77 | +0.08 / +0.62 | +0.36 / +0.51 | +0.34 / +0.37 | +0.47 / +0.35 |
| exact static bound of the built kernel | +0.69 / -0.24 | -0.12 / -0.66 | +0.15 / -0.29 | -0.57 / -0.52 | -0.78 / -0.83 |
| VALU cycles left after the greedy's shifts (diagnostic) | +0.85 / +0.99 | +0.74 / +0.98 | +0.96 / +0.93 | +0.98 / +0.87 | +0.99 / +0.83 |

The path "near" subset has 3 plans, too few to report. Reading:

- The bounds (floor, rows, static bound) still do not rank near-optimal plans; with path bits
  they rank them backwards. The rows and the static bound are still never above a plan's cycles
  (0 of 44).
- The capped floor ranks the index-bit loop plans (+0.71) as in PR #69, but not the plans
  within 30 cycles of the best (+0.19), and not path-bit plans.
- The floor alone resolves nothing among the index-bit plans at floor 989 (1,067 to 1,414); the
  tie-break picks 1,073 and the learned cap 1,039. With path bits the cap decides: `flow=0.9`
  ranks `path_flow90.json` (the best) first, `flow=0.92` misses it by 66. Below that, the
  ranking tracks the vector work left on the VALU after the greedy's shifts, a post-build
  diagnostic that follows from the cycle count and the idle vector slots (6T - I, #76; I is
  nearly constant here), not a cause stage 1 could model.

Caveats for every coefficient in the table: the plans were chosen by these surrogates (a
restricted range, 22 index-bit loop plans at floors 989 to 1,049, with heavy ties: 4 at floor 989,
10 at capped floor 996), so rank correlations are unstable; the cap `flow=0.92` was learned by the caps
loop on these index-bit builds and is scored on them (in-sample), and is applied to path bits
untuned; `flow=0.9` was set by hand on earlier builds; "floor + window rows" uses the final row
table, learned from all builds including the one scored; the "near" subset is selected on the
outcome (cycles within 30 of the best), which restricts the range of cycles and biases its
correlations towards zero; the diagnostic row is measured after the build and is not a
predictor stage 1 can use.

#### 10.0.4 Scratch

| Bit source | Valid builds | Peak live scratch (words, budget 1,536) | Budget failures |
|---|---|---|---|
| index | 28 | 1,057 to 1,473 (1,431 to 1,447 for the 1,039 plans) | 0 |
| path | 16 | 1,449 to 1,505 | 0 |

- No build failed the scratch budget. `Stage2.evaluate` now records a budget failure as a
  failed plan with its peak (it raised before), and the report lists such plans. Only the
  builder's typed failure counts (`scheduler_rs.ScratchBudgetExceeded`, args message, peak_live,
  budget, raised from `KernelBuilderError::BudgetExceeded`: the greedy pipeline's scheduler
  and address-assignment checks and the CP-SAT pipeline's final address assignment); any other
  error is re-raised. Per-section CP-SAT and merged-hint budget failures are still
  `KernelBuilderError::Other` and so a plain `RuntimeError`, not a recorded plan outcome.
  `tests/test_emission_loop.py` checks it with a real over-budget build (batch 32 under a
  300-word budget).
- With path bits, 7 of 16 builds sit at exactly 1,505 words, 31 below the budget, and all of
  them run 1,099 cycles or more; the three fastest path plans peak at 1,449 to 1,473. This is
  consistent with the greedy being held back by scratch on those plans. What sets the 1,505
  ceiling: docs/SCRATCH_CEILING_DIAGNOSIS.md (the pressure policy, not a limit; with
  `--greedy-budget-force stall` and a higher inflation threshold these plans run 1,049 to 1,098).
- No plan-level proxy predicts the peak. Over the index-bit builds the best plan features
  reach |Spearman| 0.62 (vector-op count, negative), table words +0.41, selected group-rounds
  -0.43. Over the path-bit builds, `bits-flow` group-rounds -0.59 and `mobius` group-rounds
  +0.54. The peak follows the schedule more than the plan: Spearman of peak against cycles is
  -0.87 with index bits (faster schedules keep more groups live) and +0.84 with path bits (the
  plans at the ceiling are the slow ones).
- Does stage 1 need a scratch term? Not as a feasibility cut for these plans: none failed.
  With path bits scratch is close to binding and coincides with slow schedules, so a scratch
  term may matter there. No sound or predictive proxy was found, so none is added to the model.

#### 10.0.5 What did not work, and what was not verified

| Attempt | Result |
|---|---|
| No-goods on the floor | 1,067 to 1,414. Its first plan (level 4 selected in round 15) got worse with the new flags (1,210 -> 1,414) |
| Caps on saturated engines | 1,063 at best |
| Window rows | 1,107 to 1,131. Moving gathers into round 3 still hurts |
| Any stage-1 mode with path bits under the learned cap `flow=0.92` | 1,099 at best, 66 above `path_flow90.json` (which `flow=0.9` returns) |

Not verified: why the greedy shifts fewer ops when depth-1 rounds use `bits-flow`; whether the
plans at 1,039 differ under CP-SAT or another
scheduler (no stage-2 CP-SAT was run); seeds other than the ones listed; the probes cover
round 4 only.

Reproduction (one build at a time; about 3 s per build including proof and validation):

```bash
L="uv run python -m scripts.emission_structure loop"; R=artifacts/rerun
$L run --load-tail --state $R/idx_seeds.json --modes ""
for m in nogood caps capsu rows; do cp $R/idx_seeds.json $R/idx_$m.json; done
$L run --load-tail --state $R/idx_nogood.json --modes nogood --budget 6 --patience 4 --seed-plan gather
$L run --load-tail --state $R/idx_capsu.json --modes caps-underfilled --budget 7 --patience 4 --seed-plan gather
cp $R/idx_capsu.json $R/idx_nogoodcap.json
$L run --load-tail --state $R/idx_nogoodcap.json --modes nogood --nogood-caps flow=0.92 --budget 8 --patience 8 \
  --seed-plan gather
$L run --load-tail --state $R/idx_caps.json --modes caps --budget 5 --patience 3 --seed-plan gather
$L run --load-tail --state $R/idx_rows.json --modes rows --budget 4 --patience 3 --seed-plan gather
P="--load-tail --select-bit-source path"
$L run $P --state $R/path_seeds.json --modes "" --seed-plan docs/emission_plans/path_flow90.json \
  --seed-plan docs/emission_plans/flow90.json --seed-plan docs/emission_plans/floor_optimal.json
cp $R/path_seeds.json $R/path_capsu.json
$L run $P --state $R/path_capsu.json --modes caps-underfilled --budget 6 --patience 3 \
  --seed-plan docs/emission_plans/path_flow90.json
cp $R/path_capsu.json $R/path_nogoodcap.json
$L run $P --state $R/path_nogoodcap.json --modes nogood --nogood-caps flow=0.92 --budget 6 --patience 6 \
  --seed-plan docs/emission_plans/path_flow90.json
# probes: path_flow90.json with access[4] = {gather 12, bits-flow 20}, {gather 11, bits 21}, {gather 13, bits 19}
cp $R/path_seeds.json $R/path_probe.json
$L run $P --state $R/path_probe.json --modes "" --seed-plan docs/emission_plans/path_flow90_probe_A.json \
  --seed-plan docs/emission_plans/path_flow90_probe_B.json --seed-plan docs/emission_plans/path_flow90_probe_C.json
$L report --state $R/idx_rows.json --extra-state $R/idx_nogood.json --extra-state $R/idx_caps.json \
  --extra-state $R/idx_capsu.json --extra-state $R/idx_nogoodcap.json --caps flow=0.92 --near 30 \
  --json $R/report_idx.json
$L report --select-bit-source path --state $R/path_nogoodcap.json --extra-state $R/path_probe.json \
  --caps flow=0.92 --near 30 --json $R/report_path.json
```

### History: the PR #69 measurement (shaped greedy without the load-tail flags; superseded)

**Conclusion then (negative; superseded by section 10.0).** Feeding greedy measurements back into the structure model did not
beat `docs/emission_plans/flow90.json` (1,104 / 1,106, development greedy measurement). The best
loop found **ties** it: the learned-cap loop reaches 1,104 / 1,106 in 3 builds with no manual
sweep, and five different plans with floors 994 to 997 all land at exactly 1,104 / 1,106.
Nothing in 32 loop-state builds went below. The time-aware rows are argued in form (section
10.3: a Z3 lemma for the engine coupling, a hand argument for the windows, a randomized check of
the whole), but over
the plans near the optimum no lower bound stage 1 can compute ranks them, and the rows rank them
worse than the bare floor. So stage 1 should not be trusted to choose among plans within about
20 cycles of each other. Its floor and the learned caps get within that distance of the best
plan, and the last cycles depend on how the greedy schedules each plan.

All numbers in this section: 16 rounds, 32 groups, `--merge-hash-stages --index-form mirrored`,
the shaped greedy (`--greedy-barriers none --greedy-priority wavefront --greedy-split-shift
--pressure-inflation-threshold 0.95`) for every build. They are development measurements with
the greedy, not recorded benchmark results. Every build: counts predicted exactly, PROVED
(dataflow replay) and PASSED (`--validate`). The flow90 kernel rebuilt here also passes
`./scripts/check_upstream.sh --strict` (1,106 cycles). Budget: 34 sixteen-round builds at 32
groups (2 reference builds + 32 in the loop states), one at a time, greedy only.

### 10.1 The loop

`scripts/emission_loop.py` (`python -m scripts.emission_structure loop run|report`). Each
iteration: (1) stage 1 solves for a plan (`solve_plan`, about 2 s); (2) one shaped-greedy build,
proved and validated; (3) the scheduler JSON is read: cycles, per-engine utilisation in 10
buckets (start-up, steady state, tail), the scheduler's own floor and binding engine, the exact
static head-body-tail bound, and per op class the work, head and tail; (4) feedback; (5) stop on
the iteration budget, `--patience` iterations without improvement, or an infeasible stage 1.
Builds are cached in a state file, so a plan is never built twice and modes can share seeds.
The state records the SHA-256 of the scheduler extension that made its builds and `run` refuses a
state from another build. Stage-1 solves take a deterministic-time budget (`--deterministic-time`,
default 20; at 16 rounds and 32 groups each solve proves optimality in under 0.2 units, so the
budget never binds and the plan does not depend on machine load); the trace records, per
stage-1 call, every CP-SAT solve (main, windows floor, tie-break) with its status, wall and
deterministic time and whether it stopped on the wall clock.

The traces in `docs/emission_plans/loop_report.json` predate three of these changes; none
changes them. They were run with the wall-clock limit only (every solve in them reports
`optimal`, so they ended on optimality, not on the clock). Rows mode cut with `M < 1,104`, which
never closed a run and is far above the M of every plan it picked (995, 996). And the no-goods
of the seeds `bits-flow+depth4` and `mobius+depth4`, which select the root with bits-flow /
mobius and so are not the arrangement stage 1 emits (it keeps the root on bits), cut their model
points unbuilt. Those points have floors 1,077 and 1,219, above every objective any recorded
iteration picked (at most 1,049), so the cuts never changed a pick.

| Feedback | What it adds to stage 1 | Bound or heuristic |
|---|---|---|
| (a) `nogood` | A no-good cut per built model point (`plan_model_key`: the group counts per round and encoding, plus tail patterns with `--values-only`) and `floor < best cycles`. A point is cut only once the arrangement stage 1 emits for it (`canonical_rows`) is built; a seed built in another arrangement leaves the point open | Sound: the floor is a lower bound on every schedule. Weak: the incumbent never prunes (floors 989 to 1,000 against 1,104) |
| (b) `caps` | Learned `max_util` per engine. From the best plan, cap an engine the plan uses at >= 90% at its use minus a step (0.04, halved when nothing is left); keep it if cycles improve. Rule `saturated`: an engine the schedule runs at >= 97% in its steady state. Rule `underfilled`: an engine the schedule fills less than the plan needs, largest shortfall first | Heuristic. It generalises `--max-util flow=0.9` |
| (c) `rows` | Objective M >= T and, per window (t, q), M >= t + q + `window_floor`(work with head >= t and tail >= q), as linear rows over the plan variables; no-goods; `floor < best cycles` (default `--rows-cut sound`) | Row form argued (coupling proved); the per-class table it is fed is observed (section 10.3), so M is not a bound on an unbuilt plan and `M < best cycles` would be a heuristic cut. It is used only with `--rows-cut heuristic`, as `M < best + e` (e the largest overestimate seen so far), and its closing is reported as the heuristic cut closing, never as exhaustion |
| (a) under (b)'s cap | No-good enumeration of plans in capped-floor order (`--nogood-caps flow=0.92`) | Heuristic (a capped floor is not a bound, so no incumbent cut) |

The window rows need work per op class as a function of the plan. SSA ops carry
`source_info` (round, group, phase). The hash, index update and node XOR have a round and no
group, and are plan-independent per round ("round classes"). Tree-access ops have a group and
are charged per group using encoding e in round r ("group classes"). The coefficients in stage 1
are the class counts on the plan's n[r, e], with every class whose minimum head is >= t and
minimum tail is >= q. Windows are all pairs of observed head and tail values (5,028 windows at
32 groups; the solve still takes about 2 s). A window is kept only if plan-independent work
lies in it, so M >= t + q holds for every plan.

### 10.2 Iteration trace (PR #69, without the load-tail flags)

Seeds (built once, shared by every mode):

| Seed | Floor | Window rows (final table) | Cycles (sched / sim) |
|---|---|---|---|
| `gather` everywhere | 1,810 | 1,823 | 1,850 / 1,852 |
| flags `bits`, level 4 on both visits | 1,124 | 1,109 | 1,171 / 1,173 |
| flags `bits-flow`, level 4 on both visits | 1,077 | 1,063 | 1,698 / 1,700 |
| flags `mobius`, level 4 on both visits | 1,219 | 1,203 | 1,263 / 1,265 |
| `floor_optimal.json` | 989 | 1,021 | 1,125 / 1,127 |
| `flow90.json` | 997 | 1,029 | **1,104 / 1,106** |

(a) No-goods, floor objective. It walks through floor-989 neighbours of the floor-optimal plan
and stops on patience:

| Iter | Plan (choice rounds that differ from floor-optimal) | Floor | Cycles |
|---|---|---|---|
| 0 | level 4 selected in round 15 (x17), gathered in round 4 | 989 | 1,210 / 1,212 |
| 1 | round 4: one group bits instead of bits-flow | 989 | 1,125 / 1,127 |
| 2 | round 12: one group bits | 989 | 1,125 / 1,127 |
| 3 | round 4: two groups bits | 989 | 1,127 / 1,129 |
| 4 | round 1: one group bits | 989 | 1,125 / 1,127 |

(b) Learned caps, rule `saturated`. It caps VALU and load, the engines the schedule runs full,
and never flow (steady flow 79% to 90%):

| Iter | Caps solved under | Plan floor / capped T | Cycles | Feedback applied |
|---|---|---|---|---|
| 0 | none | 989 / 989 | 1,125 / 1,127 | cap valu 0.96 |
| 1 | valu 0.96 | 1,017 / 1,017 | 1,121 / 1,123 (best) | cap load 0.96 |
| 2 | valu 0.96, load 0.96 | 991 / 1,022 | 1,128 / 1,130 | revert; cap valu 0.92 |
| 3 | valu 0.92 | 1,049 / 1,049 | 1,160 / 1,162 | revert; cap load 0.98 |
| 4 | valu 0.96, load 0.98 | 997 / 1,018 | 1,121 / 1,123 | cap valu 0.94 |
| 5 | valu 0.94 | 1,033 / 1,033 | 1,135 / 1,137 | cap load 0.99 |
| 6 | valu 0.96, load 0.99 | 1,005 / 1,018 | 1,120 / 1,122 (best) | cap load 0.98 |
| 7 | valu 0.96, load 0.98 | (plan of iter 4, not rebuilt) | 1,121 / 1,123 | cap valu 0.95 |
| 8 | valu 0.95, load 0.99 | 1,013 / 1,026 | **1,118 / 1,120** (best) | cap load 0.98 |
| 9 | valu 0.95, load 0.98 | (plan of iter 6) | 1,120 / 1,122 | budget |

(b) Learned caps, rule `underfilled`. The plan needs flow at 100% of its floor, but the
schedule fills it at 84% to 90%, so the rule caps flow:

| Iter | Caps solved under | Plan | Floor / capped T | Cycles |
|---|---|---|---|---|
| 0 | none | floor-optimal | 989 / 989 | 1,125 / 1,127 |
| 1 | flow 0.96 | r1, r11 bits; r4 gather x16 + bits-flow x16 | 993 / 993 | 1,116 / 1,118 |
| 2 | flow 0.92 | r1, r12 **mobius**; r4 gather x16 + bits-flow x16 | 994 / 996 | **1,104 / 1,106** |
| 3 | flow 0.88 | as 2, r4 gather x17 + bits-flow x15 | 997 / 999 | 1,104 / 1,106 |
| 4, 5 | flow 0.90, 0.91 | `flow90.json` itself (not rebuilt) | 997 / 997 | 1,104 / 1,106 |

(a) under the learned cap `flow=0.92`, next plan by capped floor, no-goods:

| Iter | Plan | Floor | Cycles |
|---|---|---|---|
| 0 | r0-1 bits; r2-3 bits-flow; r4 gather x16 + bits-flow x16; r11-12 bits; r13-14 bits-flow | 994 | 1,104 / 1,106 |
| 1 | r1-3 bits-flow; r4 x16 / x16; r12 bits-flow, r13 bits, r14 bits-flow | 994 | 1,111 / 1,113 |
| 2 | r1-3 bits-flow; r4 x16 / x16; r12-14 bits-flow | 993 | 1,125 / 1,127 |
| 3 | r1 bits-flow, r2 bits, r3 bits-flow; r4 x16 / x16; r12-14 bits-flow | 994 | 1,111 / 1,113 |
| 4 | r1-3 bits-flow; r4 x16 / x16; r12 bits, r13-14 bits-flow | 993 | 1,112 / 1,114 |
| 5 | r0-1 bits; r2-3 bits-flow; r4 x16 / x16; r12 mobius; r13-14 bits-flow | 995 | 1,104 / 1,106 |

(c) Window rows, no-goods, `M < 1,104`. Stage 1 now prefers gathering 2 or 3 groups in round 3
and 8 in round 4: loads can then start about 10 cycles earlier, which lowers the load window
from about 1,021 to 995. The schedules are worse:

| Iter | Plan | Floor | M (rows) | Exact static bound | Cycles |
|---|---|---|---|---|---|
| 0 | r1-2 bits-flow; r3 gather x2 + bits-flow x30; r4 gather x8 + bits-flow x24; r12-14 bits-flow | 996 | 996 | 993 | 1,150 / 1,152 |
| 1 | as 0 with r3 gather x3, r12 bits | 995 | 995 | 995 | 1,127 / 1,129 |
| 2 | as 1 with r12 bits-flow | 995 | 995 | 994 | 1,150 / 1,152 |
| 3 | as 2 with r1 bits | 995 | 995 | 995 | 1,130 / 1,132 |
| 4 | as 2 with r1 mobius | 995 | 995 | 995 | 1,130 / 1,132 |

Plans that tie `flow90.json` at 1,104 / 1,106 (all PROVED and PASSED): the `underfilled` loop's
iterations 2 and 3, and the capped no-good iterations 0 and 5. None is checked in: none beats
flow90.

### 10.3 Which rows are bounds

| Claim | Status |
|---|---|
| Row form: for any op set, makespan >= t + q + `window_floor`(ops with head >= t and tail >= q), with heads and tails as in `scripts/static_bounds.py` (minimum latency over encodings). Selects are charged one flow slot or one fixed VALU slot, shiftable vector ops one VALU slot or 8 ALU slots, consts and eliminable broadcasts nothing | Three parts (`verification/window_rows_proof.py`, registered in `verification/verify.py`). (1) Every slot of a window op lies in [t, M - 1 - q]: **argued by hand** (induction along edges of latency >= 1 out of every slot, for every encoding: vselect, two-op FMA select, one-op delta select, shifted lanes). (2) WR3, the engine coupling: any per-engine split of the window's ops that fits in S cycles passes `_window_fits(S)`, which is monotone in S: **proved by Z3 for all counts and spans** on the real machine and the six scaled machines, with the transcription checked against the Python function. (3) WR1, the composition: a **randomized check**, not a proof, against the reference model of `verification/static_bounds_proof.py`, which now includes the one-op delta select that bits-flow plans emit (multiply_add at x, visible at x + 1; before, it could not represent it): 2,000 random 3-7 op DAGs at VLEN 2, 815 with a delta select, no violation (150 in the proofs suite). WR1c: 400 instances drawn so that the window row is above every per-engine row (the coupling binds), no violation (40 in the suite); before, the coupling bound on 39 of 2,000 instances. WR2 (non-vacuity): adding 1 to every non-trivial window is violated on 1,763 of 2,000 |
| `window_floor` is exact for its counts and monotone | Brute force over every resolution (`tests/test_emission_loop.py`) |
| The class table: every plan's per-group class counts, heads and tails are >= the table's (minimum over built plans) | **Observed, and false in general.** A class's head and tail depend on the encodings of the group's other rounds. The first plan that gathers in a round after selecting in earlier rounds lowers them by 5 to 22 cycles. Over 26 loop plans, 2 contradicted the table they were checked against (9 class fields). For one of them (`rows` iteration 0) the plan's own row bound was overestimated: 995 at solve time, 993 from its own classes. Among the seeds, the floor-optimal plan was overestimated by 9 (1,020 against 1,011). The final table never puts a plan's row bound above its cycles (0 of 32) |
| Floor (whole emission, `choice_floor`) | Bound (section 4) |
| Capped floor | Not a bound: a heuristic objective |

So (c) as built is "row form argued (coupling proved by Z3, containment by hand) and checked
(part 3, randomized), over an observed
table". Making the table a proved bound
would need class heads and tails computed as a minimum over the encodings of the neighbouring
rounds, not as a minimum over plans seen so far.

### 10.4 Surrogate quality (PR #69, superseded by 10.0.3)

Over every valid build (32 distinct plans across the loop states, seeds included) and over the
26 plans the loops proposed. "Loop plans" are the regime that matters: everything there is
within 110 cycles of the best. Every point and the full trace:
`docs/emission_plans/loop_report.json`.

Caveats, which apply to every coefficient below:

- The plans are not a random sample. Each loop plan was chosen by one of these surrogates
  (the floor, the capped floor or the rows), so the range of each surrogate is restricted
  (floors 989 to 1,049 among loop plans, 20 of 26 within 989 to 997) and ties are heavy (the
  26 loop plans take 12 distinct floors, 5 each at 989 and 995; 15 distinct cycle values, 4 at
  1,104 and 4 at 1,125). Rank correlations on such data are unstable: a few plans move rho a
  lot.
- The learned cap `flow=0.92` was learned by the caps loop on these same builds, and it is
  scored on them: its rho is in-sample. `flow=0.9` was set by hand before the loop, but on
  earlier builds of the same structure, so it is not out-of-sample either.
- "floor + window rows" uses the final row table, learned from all builds including the one
  scored; at solve time each plan saw an earlier, partly different table.
- None of these is evidence that a surrogate will rank plans it has not seen.

| Surrogate | All builds (n = 32): Pearson / Spearman | Loop plans (n = 26): Pearson / Spearman |
|---|---|---|
| floor (`choice_floor`) | +0.82 / +0.30 | +0.18 / +0.03 |
| floor + window rows (final table) | +0.80 / +0.03 | +0.00 / **-0.41** |
| capped floor, learned `flow=0.92` | +0.82 / +0.75 | +0.32 / **+0.64** |
| capped floor, `flow=0.9` | +0.83 / +0.73 | +0.33 / +0.56 |
| exact static bound of the built kernel (`schedule_report`, any encoding) | +0.74 / -0.13 | -0.00 / -0.42 |

Reading:

- Over all builds the Pearson r of about 0.8 is carried by the extreme seeds (1,700 and 1,850
  cycles). Among near-optimal plans the floor carries no ranking information.
- The time-aware rows make the ranking worse. They are true lower bounds on this emission, but
  what they see (when the first gather can issue, when the last can end) is not what limits the
  greedy. Moving gathers earlier lowers the rows and raises the measured cycles. The exact
  static bound of each built kernel behaves the same (-0.42), so this is a limit of
  head-body-tail reasoning here, not of the observed table.
- Only the capped floor ranks plans, because the cap encodes a fact about this greedy (it
  does not fill flow beyond about 90% while loads and the VALU are full). That is a property of
  the scheduler, not of the plan. A different scheduler would need different caps, so a
  learned cap must be re-learned whenever stage 2 changes.

### 10.5 What did not work (PR #69)

| Attempt | Result |
|---|---|
| (a) no-goods on the floor | Enumerates floor-989 neighbours (1,125 to 1,212). The incumbent cut never fires: floors are about 110 below the cycles |
| (b) caps on the engines the schedule saturates | 1,118 at best: capping VALU and load lowers neither |
| (c) window rows in the objective | 1,127 to 1,150: stage 1 moves gathers into round 3, which the rows reward and the greedy does not |
| Caps at 4 groups | At 4 groups every schedule is latency-bound (steady utilisation about 50%), so no rule finds an engine to cap. The small shape is good for testing the mechanics only |
| The plateau at 1,104 | Five plans with floors 994 to 997 and different structures in rounds 1, 4 and 12 all schedule to exactly 1,104. The remaining gap (about 107 above the floor, section 5) is not reachable by choosing the structure with this greedy. Superseded: the cause was the greedy's load tail (PR #73); with the load-tail flags these plans run 1,039 to 1,063 (section 10.0) |

Reproduction (one build at a time, about 0.3 s per greedy build plus proof and validation):

```bash
L="uv run python -m scripts.emission_structure loop"
$L run --state artifacts/benders/seeds.json --modes ""            # the six seeds
for m in nogood caps capsu rows; do cp artifacts/benders/seeds.json artifacts/benders/$m.json; done
$L run --state artifacts/benders/nogood.json --modes nogood --budget 8 --patience 5 --seed-plan gather
$L run --state artifacts/benders/caps.json --modes caps --budget 10 --patience 5 --seed-plan gather
$L run --state artifacts/benders/capsu.json --modes caps-underfilled --budget 10 --patience 5 --seed-plan gather
$L run --state artifacts/benders/rows.json --modes rows --budget 10 --patience 5 --seed-plan gather
cp artifacts/benders/capsu.json artifacts/benders/nogoodcap.json
$L run --state artifacts/benders/nogoodcap.json --modes nogood --nogood-caps flow=0.92 --budget 8 --patience 6 \
  --seed-plan gather
$L report --state artifacts/benders/rows.json --extra-state artifacts/benders/nogood.json \
  --extra-state artifacts/benders/caps.json --extra-state artifacts/benders/capsu.json \
  --extra-state artifacts/benders/nogoodcap.json --caps flow=0.92               # 10.4
uv run --extra verify python -m verification.window_rows_proof --count 2000 --coupled 400   # WR1, WR1c, WR2, WR3
```

## CP-SAT refinement with measured issue demand (November 29, 2026)

Run from the project root with the scheduler extension installed:

```sh
python -m scripts.emission_structure refine --full-output --budget 40 --place --rewrites \
  --out winner.json --trace proposals.json --save-kernel winner-kernel.json
sh scripts/check_upstream.sh --strict --kernel winner-kernel.json
```

This experiment uses the full-output 16-round, 256-lane path-bit configuration and the
scheduler settings in `scripts/justify_on_best_sweep.py`. The first stage derives the
tree-access cost table from SSA and solves the existing count model with its 90% flow cap.
Each subsequent solve searches around the fastest measured plan. The solver may change
any one choice round per proposal, moving groups in increments of 8, 4, 2 or 1. A no-good
cut excludes each previously proposed count vector. Scheduling uses the shaped greedy
with ten justification passes.

For each incumbent the optimizer counts the issued load slots, flow slots, and combined
arithmetic slots (one vector slot equals eight scalar slots). It subtracts the model's
nominal demands and adds the three differences to the next objective. This lets CP-SAT
price a change relative to the work the scheduler actually issued. The corrections are
estimates that can change when a candidate is built. The search accepts improvements
by simulator cycles.

| Stage, starting with no seed file | Best simulator cycles |
|---|---:|
| Global stage-one CP-SAT solve | 1,014 |
| Count refinement, capacity-only control, 40 proposals | 1,008 |
| Count refinement with issue feedback, proposal 2 | 1,004 |
| Same run, proposal 21 | 1,002 |
| CP-SAT placement at fixed counts | 1,001 |
| CP-SAT choice of global emission rewrites | 995 |

Placement measures single-group encoding changes in mixed rounds. CP-SAT uses these
measurements to propose count-preserving exchanges, which are scheduled and scored.
Rewrite search measures CP-SAT-selected single changes and uses their measured costs
to rank combinations of gather-XOR reassociation, early index terms, and select-XOR
pushdown. Turning off select-XOR pushdown improved the winning access plan. These
sequential decisions leave joint search over access counts, placement and rewrites open.
The count-stage budget excludes placement calibration and rewrite builds.

The output plan records the full winning configuration in `build_options`. To rebuild
with the Python API, pass the document as `emission_plan` and its `build_options` as
keyword arguments to `build_kernel_with_args`. The trace records proposed plans, solve
statuses and measured scores. The saved kernel runs directly under the strict upstream
checker. Repeating with `--capacity-only` gives the count-objective control.

## Choosing a two-level packet band

The optimizer reached 969 schedule cycles and **971 simulator cycles** on the full
16-round, 256-element benchmark. The access plan stores both values and indices.
The following comparison holds scheduler settings and rewrite flags fixed.

| Access plan | Packet groups | Simulator cycles | Peak live scratch |
|---|---:|---:|---:|
| Independently optimized ordinary access | 0 | 990 | 1,474 |
| Winning tree mix with packets disabled | 0 | 1,041 | 1,431 |
| Winning tree mix and packet coverage | 26 | 971 | 1,420 |

The first solve stage chooses how many groups fetch levels 5 and 6 together. A
positive choice pays once to pack 32 three-word subtrees into the input index
buffer. Each selected lane uses one unaligned vector load for its parent and
both children. The parent XOR runs during the transpose; the next round selects
the child using the branch bit. Other groups gather normally. The scheduler
orders all reads and writes to the reused index buffer. This historical build
also restored the final indices. Memory dependencies constrain group
admission while independent data chains keep their stagger priorities.

With the 990-cycle tree mix as the seed, CP-SAT measured all 32 positive prefixes
and made 48 joint proposals. Each joint solve selects a prefix and a shallow
round encoding change. The search updates its estimate of engine demand and
moves to the best measured positive plan while retaining the zero-packet incumbent.
The winning proposal exchanged some shallow select work for gathers, spending
the load slots freed by the packet band. The simulator scores each complete
kernel; optimality of the complete kernel remains open.

Reproduce the search with a current native scheduler build:

```sh
python -m scripts.emission_structure refine --full-output \
  --seed-plan docs/emission_plans/no_packet_990.json --budget 0 \
  --packet-budget 32 --joint-packet-budget 48 \
  --out winner.json --trace trace.json --save-kernel winning-kernel.json
sh scripts/check_upstream.sh --strict --kernel winning-kernel.json
```

For a single historical replay, pass `--full-output --seed-plan docs/emission_plans/packet26.json --budget 0`
and omit both packet search budgets. Full-output reference checks passed on three
seeds, along with strict upstream correctness and all eight speed tests.
Memory-aware dataflow replay proves the scheduled kernel matches its emitted SSA
under benchmark headers and zero initial indices on both simulator layouts.
The separate canonical-SSA equivalence checker cannot certify programs that
overwrite the index buffer and later read it.

## Eliminating dead final index stores

The declared benchmark output is the final value of every lane. Final stores to
the index buffer can be dropped, and SSA dead-code elimination then removes the
arithmetic used only by those stores. Packet setup still writes into that buffer
because later loads consume its contents.

| Output and packet coverage | Simulator cycles | Store slots | Peak live scratch words |
|---|---:|---:|---:|
| Values and indices, 26 groups (control) | 971 | 76 | 1,420 |
| Values, same 26 groups | 962 | 44 | 1,355 |
| Values, CP-SAT selected 23 groups | 961 | 44 | 1,323 |

The matched 26-group comparison removes 32 final index stores, 408 scalar ALU
instructions and 57 vector ALU instructions. All 32 value stores and 12 packet
setup stores remain. With the same per-round access choices, all 33 prefix sizes
were measured. Prefixes of 22, 23, 24, 28 and 29 groups tied at 961 cycles.

Rebuild the saved CP-SAT plan and check it against the vendored upstream harness:

```sh
python -m scripts.emission_structure refine \
  --seed-plan docs/emission_plans/values_packet.json --budget 0 \
  --out replay.json --save-kernel values-packet-kernel.json
sh scripts/check_upstream.sh --strict --kernel values-packet-kernel.json
```

## Choosing shallow packets and the root XOR

Starting from the 961-cycle values-only plan, CP-SAT chooses four counts before
scheduling. Two decide how many groups use a shared depth-3/4 packet table on
each visit. One controls depth-5/6 packets. The fourth lets groups skip the
matching XOR masks on the input and root during round zero. Subsequent root
visits keep the usual representation. The shallow table costs three vector
stores once and serves both visits.

The search measures single-axis changes, explores combinations at the limits
of the range, then alternates between untested pairs of coverage levels, local
moves around the best measured point and candidates ranked by predicted cycle
and engine demand. The simulator decides which plan to retain.

With the new features off at the start, the 80-proposal run first reached **953**
on proposal 48. It chose shallow packet coverage of **2 groups on the first
visit and 32 on the second**, all 32 deep packet groups, and raw inputs and root
for 31 groups. The emitted kernel took 951 schedule cycles, used 1,330 of 1,536
scratch words, and passed strict upstream correctness and all eight speed tests.

Holding the winning access rows and deep coverage fixed isolates the two changes.

| Shallow coverage (first, second) | Raw-root groups | Simulator cycles |
|---|---:|---:|
| 0, 0 | 0 | 966 |
| 0, 0 | 31 | 964 |
| 2, 32 | 0 | 958 |
| 2, 32 | 31 | 953 |

The earlier 961-cycle plan used 23 deep groups. At that coverage, an exhaustive
raw-root sweep with shallow packets off reached 957. Each score in the table
uses 32 deep groups.

Run the search from the original seed:

```sh
python -m scripts.emission_structure refine \
  --seed-plan docs/emission_plans/values_packet.json --budget 0 \
  --tree-prefix-budget 80 --out winner.json --save-kernel kernel.json --trace trace.json
sh scripts/check_upstream.sh --strict --kernel kernel.json
```

For a direct replay, use `--seed-plan docs/emission_plans/values_tree_xor.json`
and omit `--tree-prefix-budget`.

## Fusing deep window loads with the first XOR

The opt-in finished-SSA rule `--transform fused-load-window` recognizes mirrored
gathers at depths 8 through 10 whose loaded vector feeds a single XOR. It proves
the depth from the index's bit path, verifies the broadcast tree pointer and
level endpoint, and checks that the eight scalar loads read the address vector
in lane order. It also requires that no other operation reads or keeps the
gather or addresses live. Loads and XORs with op-level traces are left alone.

For depth `d`, let `L = 2^(d+1)-2` be the last index and `n` the mirrored
index. The old load reads the word at `forest_p + L - n`. A `vload`
starting at `forest_p + (L - 7) - n` reads the same word into lane 7.
The lowest possible first word has tree offset `2^d - 1 - 7` and the highest
possible last word is `L`. The matcher requires both to be within the tree. It
records the eight-word footprint for memory dependence analysis and keeps each
load in its original position. This works with both the seven-word upstream
header and the eight-word local header because the base comes from the header
pointer. Eight scalar XORs read lane 7 from their respective windows and write
directly to the next vector's scratch lanes.

On the saved `values_tree_xor.json` plan, the enabled rule matches 96
group-rounds under either output contract, covering 768 lane loads. Each group still uses one
vector address subtraction and eight load slots. DCE replaces the three
shared address bases with three shifted bases at the same operation cost.
The source SSA exchanges 96 shiftable vector XORs for 768 scalar XORs. The
normal scheduler already shifts some vector operations, so the emitted slot
counts do not differ by those amounts.

| Output contract | Window rule | Schedule cycles | Upstream cycles | Peak live scratch words | ALU slots | VALU slots | Load slots |
|---|---|---:|---:|---:|---:|---:|---:|
| Values | Off | 951 | 953 | 1,330 | 11,275 | 5,656 | 1,816 |
| Values | On | 950 | 952 | 1,466 | 11,259 | 5,658 | 1,816 |
| Values and indices | Off | 969 | 971 | 1,429 | 11,507 | 5,761 | 1,817 |
| Values and indices | On | 969 | 971 | 1,433 | 11,499 | 5,762 | 1,817 |

All four schedules pass dataflow replay and strict upstream tests. The local
simulator also compares the outputs under the declared contract on seeds 11,
99 and 1729. Upstream's correctness test observes values. A separate comparison
against the vendored upstream reference verifies both arrays for the two
values-and-indices builds on those same seeds.

The one-based pointer alternative would remove the gather address subtraction
after the first deep gather in a consecutive run. With `q = idx + 1`, the
reference traversal gives `q_next = 2*q + right`, where `right` is the low
bit of the reference hash. With gather-XOR reassociation, the next gather
already forms the reference hash as the previous lazy hash XOR the deferred
odd constant. Bringing that independent XOR before the gather makes the right
bit available to an AND and a multiply-add. A `vload` at `q` would read the
node at lane `forest_p - 1`, which is lane 6 upstream and lane 7 locally. This
alternative needs a layout-specific lane or runtime selection. The results
above use the portable shifted base.

To reproduce the matched builds with the installed Rust extension:

```sh
python - <<'PY'
from collections import Counter
from generate_ssa_kernel import save_kernel_to_json, validate_kernel
from kernel_build_args import build_kernel_with_args
from solver.emission_plan import expand_plan, load_plan

plan = load_plan("docs/emission_plans/values_tree_xor.json")
rows = expand_plan(plan, 16, 32, 10)
for contract in ("values", "both"):
    for arm in ("off", "on"):
        name = f"window-{contract}-{arm}"
        values_only = contract == "values"
        options = dict(plan["build_options"], values_only=values_only,
                       transform=["fused-load-window"] if arm == "on" else None)
        instrs, stats = build_kernel_with_args(
            emission_plan=rows, output_json=f"{name}-schedule.json",
            verbose=False, **options)
        assert all(validate_kernel(instrs, 10, 256, 16, seed, values_only)
                   for seed in (11, 99, 1729))
        save_kernel_to_json(instrs, f"{name}-kernel.json", 10, 256, 16, 11, values_only)
        counts = Counter()
        for bundle in instrs:
            counts.update({engine: len(slots) for engine, slots in bundle.items()})
        print(name, stats["cycles"], stats["peak_live"], stats["transform_sites"], dict(counts))
PY
for kernel in window-*-kernel.json; do
    sh scripts/check_upstream.sh --strict --kernel "$kernel"
done
```

## Reusing a packet for two dependent reads

Set `--packet-levels 3` to stage breadth-first seven-word records for depths
5 through 7. The producer mixes the record root into the incoming value and transposes
the descendant lanes into vectors. The first branch bit selects the depth-6 node and, in
parallel, narrows the four depth-7 candidates to two. The second bit selects
between those two. Depth-7 reuse adds four lane copies per item and three
vector selects per group. `--packet-third-level-groups N` limits this extra
work to the first `min(N, packet_groups)` groups. Setting `--packet-groups 0`
disables deep packets even when the cap is positive. The rest of the packet
prefix reuses the depth-6 read and gathers depth 7 from the original tree.

`--packet-layout packed` stores 32 records with stride seven. The last
record starts at index-buffer word 217 and its eight-lane load reads through
word 224. The transpose consumes words 217 through 223. The three-word
shallow table may start at word 224. The full-width memory dependence range
includes that shared lane and orders the load against shallow setup and final
index stores. `--packet-layout aligned` has stride eight and uses all 256
index words for the deep table, so the aligned layout and a shallow table
together require 288 index words. Shapes with insufficient storage or an
incomplete source band are rejected. A wrapped final visit uses only the
descendants it reaches and gathers from the original tree when it reaches
only the packet root.

The following runs use the checked-in `values_tree_xor.json` access rows and
greedy options. All have 32 deep packet groups. The seven-word runs with
depth-7 coverage zero isolate the staging geometry. The held-prefix sweep
tested depth-7 coverage 0, 1, 4, 8, 12, 16, 20, 24, 28, 31 and 32 in each
of the legal table configurations.

| Deep record | Shallow coverage | Depth-7 groups | Simulator cycles | Load slots | Flow slots | Peak live words |
|---|---|---:|---:|---:|---:|---:|
| 3 words, packed | 2, 32 | 0 | 953 | 1,816 | 732 | 1,330 |
| 7 words, packed | 2, 32 | 0 | 956 | 1,833 | 732 | 1,394 |
| 7 words, packed | 2, 32 | 1 | 957 | 1,825 | 735 | 1,346 |
| 7 words, packed | 2, 32 | 32 | 966 | 1,576 | 828 | 1,506 |
| 3 words, packed | off | 0 | 964 | 1,812 | 952 | 1,489 |
| 7 words, packed | off | 1 | 967 | 1,820 | 955 | 1,473 |
| 7 words, aligned | off | 1 | 966 | 1,819 | 955 | 1,473 |

The full packed variant removes 240 issued loads relative to the seed. Its
96 additional flow slots, 16 setup stores, and increased scratch pressure
accompany a 13-cycle regression. A companion sweep that gathered both
dependent reads outside the tested packet prefix reached 965 cycles with
31 packed groups and both shallow visits enabled.

With PR #116's `coalesce-loads` rewrite enabled, the two-level seed replayed at
951 cycles, the packed geometry control took 954, and the best positive prefix
also took 954 at one group. Full packed depth-7 reuse took 963 cycles with
1,551 load slots, 826 flow slots, and 1,498 peak live words. These runs retain
the seed's shallow coverage.

Reproduce the 957-cycle row with the following command. Use
`--packet-third-level-groups 0` for the staging control, 32 for full
depth-7 reuse, or omit the packet options for the 953-cycle seed.

```sh
python generate_ssa_kernel.py --use-greedy --forest-height 10 --batch-size 256 --rounds 16 \
  --emission-plan docs/emission_plans/values_tree_xor.json \
  --greedy-barriers none --greedy-priority wavefront --greedy-split-shift \
  --pressure-inflation-threshold 0.95 --greedy-load-priority final-last \
  --greedy-groups-in-flight 32 --greedy-stagger-cycles 9 --greedy-justify 10 \
  --greedy-flow-priority chain-first --greedy-alu-priority native-first \
  --merge-hash-stages --index-form mirrored --reassociate-gather-xor \
  --index-early-terms final --select-bit-source path --values-only \
  --packet-levels 3 --packet-third-level-groups 1 \
  --output-json packet-schedule.json --save-kernel packet-kernel.json
sh scripts/check_upstream.sh --strict --kernel packet-kernel.json
```

### Joint empirical memory choices

`refine --memory-budget N` asks stage-one CP-SAT for up to N measured
proposals after access selection. The selected 16-round access rows stay fixed
for this phase on the pinned 256-lane, height-10 benchmark. The existing
`--tree-prefix-axes` flag controls which deep, raw-root, and per-visit shallow
prefixes may change. When the compiler supports deep packet layouts, CP-SAT
also chooses the record layout, number of tree levels, and third-level
coverage. An aligned deep table occupies the entire index buffer, and the
third-level prefix must fit within the deep prefix.

When the compiler exposes per-round early branch-bit selection, CP-SAT can
choose a different group prefix for each producing round. A zero prefix skips
the round. A positive prefix enables matches from group zero up to that
count. The compiler still verifies that each candidate matches an eligible
producer and consumer. The selected prefixes are stored in
`early_branch_bit_groups`, with the default all-sites policy still available
when explicitly enabling `early-branch-bit` without prefixes.

Memory forwarding, load-window fusion, and load coalescing are whole-kernel
policy switches over their proved matches. The final rewrite can be
conservative bank-select, force-one bank-select, force-one scratch routing,
or force-one bank routing. Each routing proposal changes at most one
site. When the compiler provides a route site selector, CP-SAT may choose
another ordinal from the sites the compiler reported for that same build
configuration. An omitted ordinal preserves the original first-site
policy. Force-one bank-select chooses its own qualifying site. Rules and
layouts enter the proposal domain when the compiler exposes them.

Pure CSE runs after the other nonterminal rewrites and before terminal
memory rules. When the compiler exposes expression classes, CP-SAT uses one
share-or-recompute variable per discovered class in that exact build
configuration. It can compare the original recomputation policy, sharing
all classes, and mixed sharing masks. Mixed proposals include an
unrestricted rank and probes near a quarter, half, and three quarters of
the discovered classes. The initial ranking hints credit saved ALU
operations and account for a wider or longer-lived representative. Actual
schedules provide measured feedback. If sharing all exceeds scratch, a
no-share discovery build consumes one proposal. A winning mixed plan records
its class IDs and the compiler's graph signature for replay.

An initial portion of the budget measures single-policy changes at incumbent
coverage. The fitted cycle and engine-demand estimates use those measurements
to rank unseen combinations. Memory proposal ranking and its feasibility fallback use a single CP-SAT
worker and a deterministic work limit. A solve can stop before finding a
proposal. Replaying a saved winner builds its recorded options directly.
Validation and measured simulator cycles decide whether a proposal
replaces the seed. The output plan records the winning
packet settings, ordered transforms, and early prefixes. `--trace` records
predicted and measured cycles, along with the requested early coverage and
the actual sites the compiler applied.
