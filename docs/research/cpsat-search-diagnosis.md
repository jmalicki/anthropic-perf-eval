# CP-SAT primal search: diagnosis (December 2026)

Question (user, 2026-12-01): "CP-SAT should be finding optimums." At 16 rounds no
whole-program solve has improved on its greedy start, while the greedy itself swings between 891
and ~932 cycles on the same op graph depending on one stagger setting. This note asks why CP-SAT
does not find the better schedules (the primal side); the sibling study `cpsat-bounds` takes
lower bounds and proofs.

Tags: **[M]** measured (command given), **[P]** proved (argument or solver OPTIMAL/INFEASIBLE),
**[C]** conjectured. "Optimal for the restricted model" is written whenever a heuristic
restriction (ALAP cap, declared symmetry rows) is active.

Prior results not repeated here: docs/CPSAT_CONFIG_ABLATION.md (makespan-only objective helps;
nothing else moved the makespan at budget 20; the warm start dominates), section 10 of it
(`--cpsat-symmetry-rows none` beats `declared` by 8 to 17 cycles at 4 and 6 rounds / batch 64
with the makespan-only objective), docs/CPSAT_FEATURE_SURVEY.md (at 16 rounds the full-problem
workers spend the whole budget replaying the hint; the LNS ran 14 times), docs/WINDOW_OPTIMALITY_PROBE.md
and docs/STARTUP_WINDOW_PROBE.md (full-model rolling passes on the 1,012 / 1,033 kernels: every
window proved, 0 saved).

## 1. The 891 / 932 pair: what the collapse is

Same op graph (13,202 SSA ops; ids, opcodes and destinations identical), greedy settings differ
only in stagger (10 -> 891 cycles, 9 -> 932). Files:
`~/src/ape-wt/w2-int2/artifacts/integration_vc12/r16/CP+FOLD+HR+PI+R15-8+R4-8+VC/*.{stagger10,plan}.justify10.ssa.json`.

**[M]** Per 50-cycle bucket, both schedules fill the vector ALU completely (300 of 300 slots in
every full bucket). Both do the same work, 6,640 vector-op equivalents (VALU ops + scalar-ALU
lanes / 8). They differ only in how much of it runs on the scalar ALU:

| | cycles | VALU ops | scalar-ALU lanes | idle scalar-ALU lanes |
|---|---:|---:|---:|---:|
| stagger 10 | 891 | 5,321 | 10,553 | 339 |
| stagger 9 (collapsed) | 932 | 5,408 | 9,857 | 2,799 |

(2,799 - 339) / 8 / 7.5 = 41 cycles: the whole gap is idle scalar-ALU lanes, at cycles 50 to 250
(no shiftable op ready to fill them) and in the tail. The kernel is bound by the combined
VALU + ALU throughput (6 + 12/8 = 7.5 vector-op equivalents per cycle; 6,640 / 7.5 = 885.3), so
the schedule's quality is whether shiftable work is ready early enough to fill scalar lanes. That
is a global property of the start-up shape (which groups run ahead), not a local reordering, which
is consistent with full-model rolling windows finding nothing on the 1,012 kernels.

**[M] Where the idle lanes come from: the tail is a staircase.** `scripts/research/group_shape.py`
prints each group's first and last cycle. Groups start about the same in both (stagger 9 starts
the later groups slightly earlier), but they finish differently:

| group | 891: start, end | 932: start, end |
|---:|---|---|
| 24 | 464, 869 | 448, 853 |
| 27 | 547, 873 | 531, 881 |
| 29 | 600, 877 | 586, 903 |
| 31 | 655, 881 | 642, 922 |

In the 891 schedule groups 24 to 31 finish together (869 to 881). In the 932 one they finish 10
cycles apart (853 to 922), because the wavefront key keeps favouring earlier groups: the last
group takes 280 cycles from first to last op instead of 226. When only a few groups remain, the
work left is a latency chain and the scalar ALU idles. The fix is a global property (advance the
last groups earlier so all finish together); a window that keeps earlier cycles pinned can repair
only the part that lies inside the window.

## 2. Heuristic restrictions confine the model to the hint's neighbourhood

| Restriction | Status | Argument |
|---|---|---|
| Horizon `max(greedy makespan + 20, ...)` | **dominated [P]** | Every schedule longer than the greedy one is beaten by the greedy schedule, which is in the model. Removing the guard loses no optimum. |
| ALAP cap: latest cycle = greedy cycle + 15 | **heuristic** | Not a dominance argument. See 2.1. |
| `declared` symmetry rows (`sym_ord`, `sym_lex`) | **heuristic** (BUGS.md: not justified by a proven symmetry) | `checked` rows are proved (verification/group_symmetry.py). |
| Energetic ASAP/ALAP (`resource_bounds.rs`) | proved within the horizon (Z3 `RB*`) | But computed from the capped ALAP, so it inherits the cap. |

### 2.1 The cap built from one greedy point excludes the others [M]

`scripts/research/cap_superset_check.py HINT.ssa.json TARGET.ssa.json` (arithmetic, no solve):

| Hint (model built from) | Target | ops the cap excludes | slack needed to admit the target |
|---|---|---:|---:|
| stagger 9, 932 | stagger 10, 891 | 602 | 436 |
| load-key, 934 | stagger 10, 891 | 842 | 455 |
| stagger 8, 892 | stagger 10, 891 | 2,792 | 61 |
| VC9 recipe (13,203 ops): stagger 8, 932 | VC9 plan point (stagger 9), 891 | 731 | 444 |
| VC9: alu-key, 941 | VC9 plan point, 891 | 530 | 459 |

(VC12 rows: `artifacts/integration_vc12/...`, VC9 rows: `artifacts/integration_vc9b/...`, both in
`~/src/ape-wt/w2-int2`; the VC9 plan kernel is the frontier 891, `~/.cache/anthropic-perf-eval/frontier/891/VC9_plan_justify10.*`.)

From the collapsed 932 hint, the 891 schedule has 8,553 ops earlier, 692 at the same cycle and
3,957 later; 602 of the later ones are beyond the cap (413 of them setup ops with no group).
**So whole-program CP-SAT started from a collapsed greedy point cannot reach the 891 schedule:
the cap removes it.** Its "OPTIMAL" or bound would be for the restricted model.

(Remaining sections are filled in as the measurements land.)

### 2.2 The exported VC9 models: the collapse is justification blocked by scratch [M]

Exports (model build only): `cpsat-bench/r16-vc9-s9/{cap15,open}.pb` (hint = VC9 plan point) and
`r16-vc9-s8/{cap15,open}.pb` (stagger 8), `scripts/research/export_891_arm.sh`; sha256 in
`cpsat-bench/r16-vc9.SHA256SUMS`. 75,086 variables, 404,048 constraints, 13,203 ops. From the
export logs (CP-SAT pipeline greedy, policy-only bounds, split-shift hint):

| point | greedy | after `--greedy-justify 10` | justification candidates | CP-SAT hint |
|---|---:|---:|---|---|
| stagger 9 (plan) | 932 | **891** | 3 checked, 1 rejected for scratch | 891, complete and feasible |
| stagger 8 | 929 | 929 | **20 checked, 20 rejected for scratch** (peak 1,602 > 1,536 words) | 929, complete and feasible |

So the two points start from about the same greedy schedule (932 vs 929); the 891 is the
justification pass, and at stagger 8 every justified candidate exceeds the scratch budget.
(The greedy-only build of the stagger-8 point reports 932 in the neighbourhood table; the CP-SAT
pipeline's greedy gives 929 on the same op graph. The model's hint is the 929.) This points the
fine stage at scratch-aware compaction: the move that collapses is "compact while staying under
1,536 words", which is exactly what CP-SAT models and the greedy's justification does not
search.

Superset test, arithmetic part (`scripts/research/cpsat_fix_check.py`, no solve; the idx -> op
mapping is exact: 13,203 / 13,203 hinted cycles of the s9 model equal its greedy JSON):

| model (hint 929) | 891 values outside their domain | violated unconditional primary-only rows (of 70,965) |
|---|---:|---:|
| `cap15` | 1,175 (all late, up to 429 cycles) | 0 |
| `open` (cap off) | 0 | 0 |

The cap is the only domain restriction that excludes the 891 schedule. Feasibility of the fixed
891 in `open` (conditional rows, scratch cumulative) needs the solve: pending slot S.

### 2.3 Tail windows cannot repair the collapse [M, w9-cfg-verify]

One window [700, end) (W = 400, reduced model `restrict_to_window`, ~8.9k of 13.2k ops kept,
encodings free, symmetry rows none, policy-only greedy bounds, deterministic time 30, 2 workers;
VC12 recipe at bb443fde), everything before cycle 700 pinned:

| run | warm start | status | saved | bound |
|---|---:|---|---:|---:|
| plan point (stagger 9), cap lifted | 905 | FEASIBLE | 0 | 898 |
| R15-16+R4-8 arm, stagger 8, cap lifted | 905 | FEASIBLE | 0 | 898 |
| plan point, cap kept | 905 | FEASIBLE | 0 | 864 |
| 891 point (stagger 10), cap lifted | 906 | FEASIBLE | 0 | 898 |

All kernels PROVED and PASSED. With the first 700 cycles pinned the tail is within 7 cycles of
its bound (898 for that restricted model), so the collapse is decided before cycle 700 (the
start-up and the group order), consistent with section 1. Open: the window-probe path's warm
start is 905/906 at every point (greedy-only: 932/931/891), while the plain CP-SAT pipeline's
hints in the VC9 exports are 891 and 929 (section 2.2); different recipe (VC12 vs VC9) and path,
not reconciled.

### 2.4 Plain CP-SAT on the small benchmark: search presets and the open model [M]

`scripts/research/run_search_bench.sh runs/small r4b64 r6b64` (cpsat-bench exports of
cpsat-bounds, origin/main 7259e57b, objective makespan; `restricted` = production cap 15 and
declared rows, `open` = cap off, no declared rows). Budget 20 deterministic time, 4 workers,
interleaved (reproducible), each run from the model's hint:

| instance (hint) | model | `prod` | `no-lp` | `lns-only` | external LNS (window, suffix, group) | solver bound |
|---|---|---:|---:|---:|---:|---|
| r4b64 (80) | restricted | 79 | 78 | 78 | | 65 |
| r4b64 (80) | open | 79 | **76** | 77 | 77 | 65-66 |
| r6b64 (133) | restricted | 133 | 133 | 133 | | 127 (`prod`), 100 (others) |
| r6b64 (133) | open | 133 | 133 | 133 | 133 | 127 (`prod`), 100 (others) |

(`no-lp` ignores default_lp, fixed, max_lp, max_lp_sym, pseudo_costs, quick_restart,
reduced_costs; `lns-only` ignores every full-problem worker. cpsat-bounds' time-indexed LP bound:
r4b64 71, so 76 leaves at most 5.)

- Without the LP workers the incumbent moves further at 4r/b64 (78 and 76 against 79), and the
  open model is worth 2 more cycles with `no-lp`. None of these are OPTIMAL: comparisons are
  between incomplete searches.
- At 6r/b64 no preset and no neighbourhood improves the 133 hint; the LP workers' bound 127
  leaves a gap of 6.
- The LP workers are what carry the bound (127 against 100 at r6b64): drop them for search,
  keep them in a bound run. This is the first concrete change: separate primal and bound
  portfolios.

### 2.5 The Stage 1 all64 graph (bound 883, greedy 953) is flow-bound by a select encoding [M]

W2's calibrated Stage 1 graph (CF+CP+FOLD+HR, overlap at all 64 R4/R15 sites;
`~/.cache/anthropic-perf-eval/frontier/stage1/all64.*`): measured valid bound 883, greedy 953.
From its scheduler JSON:

| | all64 (953) | VC9 (891) |
|---|---:|---:|
| flow ops | **910** (slot full in every 50-cycle bucket) | 860 |
| VALU ops | 5,495 (saturated) | 5,317 |
| scalar-ALU lanes | 8,769 (about 2,700 idle) | 10,577 |

Flow: 608 fixed ops (478 vselect, 128 demanded packet selects, 2 add_imm), 16 add_imm constants,
and all 288 SelectChoice ops on flow (each has a 2-op multiply-add alternative). Vector work:
6,591 vector-op equivalents, 879 cycles at 7.5 per cycle. With m selects on the vector ALU,
flow ~ 912 - m and vector ~ (6,591 + 2m) / 7.5: they balance at m ~ 26, ~886 cycles, consistent
with the bound 883 plus ramps. So about 65 of the 70 cycles are one global encoding decision
(about 26 to 30 of 288 selects to the multiply-add form, more vector ops shifted to the idle
scalar ALU) that the greedy never takes. This is the coarse stage's per-bucket `sel` split.

### 2.6 16 rounds: first results [M]

Exports (model build only, hints complete and feasible): `cpsat-bench/r16-vc9-{s8,s9}`,
`r16-all64` (greedy 953, bound 883), `r16-chainc` (greedy 961, graph-row bound 871). Runners:
`scripts/research/export_{891_arm,all64,chain}.sh`.

- **CP-SAT improves a 16-round warm start.** `r16-vc9-s8/open.pb` (cap off, declared rows kept,
  hint 929), preset `no-lp`, 4 workers: 929 -> **928** at deterministic time 1.8; bound 886.
  The run stopped on the 3,000 s wall-clock backstop at 19.1 of 30 deterministic time, so it is
  not reproducible; a model solution, not yet lowered to a kernel.
- **No greedy warm start exists in the select-on-VALU basin.** The greedy (and its
  `--greedy-select-overflow valu`, which only handles one-op selects; W8) puts every two-op
  SelectChoice on flow. `scripts/research/list_schedule.py` (warm-start generator: greedy-order
  priority, exact per-cycle capacities, data and memory edges from the model, selects overflow to
  the vector ALU when flow is taken, scratch ignored) gives:

| graph | greedy | list schedule (shift ALU-first / VALU-first) | selects on multiply_add | flow ops |
|---|---:|---:|---:|---:|
| all64 | 953 | **951** / 964 | 40 / 16 of 288 | 874 / 896 |
| CHAINC (PROVED on both header layouts, strict 961; the earlier dataflow failure was a checker rule) | 961 | 949 / 948 | 149 / 124 of 256 | 807 / 828 |
| r4b64 (control) | 80 | 84 / 86 | 18 / 19 of 32 | 25 / 24 |

  With longest-path priority instead of the greedy's order it gives 1,192 to 1,237 on all64: the
  greedy's wavefront order is worth keeping as the priority. These hints are scratch-unchecked;
  CP-SAT checks them when they are solved.

### 2.7 A redundant row excludes a PROVED schedule: `capacity_valu` on CHAINC v2 [M]

CHAINC v2 (W3: the chain's fixed flow selects became SelectChoices with constant arms; greedy
897, PROVED, strict upstream). In both exports CP-SAT reports "the solution hint is complete, but
it is infeasible". `scripts/research/check_hint_rows.py` evaluates every constraint on the hint:
exactly one is violated, `capacity_valu`, short by 39. The row (model.rs, "Direct capacity linear
constraints") charges every SelectChoice outside a CSE group as 2 VALU ops when it takes the
multiply-add path; the 128 constant-arm selects have a precomputed delta
(`select_fma_vector_ops = 1`), so they cost 1. The hint has 78 of them on multiply-add, an
overcharge of 78. The row is documented as implied by the VALU cumulative (T15); with this
coefficient it is not, and it cuts a valid schedule (case (c) of the worker rules: a bug, not a
search failure). Same family as `capacity_load` (#297). Other exports have no one-op selects
outside CSE groups (all coefficients match), so earlier results are unaffected. Fix: coefficient =
the op's multiply-add op count. For experiments the row is dropped in Python
(`runs/v2.open.nocv.pb`): a correct redundant row only restates the cumulative, so dropping it
restores the true model; the hint then violates nothing.

### Pitfalls met in this study (tooling)

- `shifted_alu_cycles` in the scheduler JSON lists the lane cycles of **split** shifts only (499
  of 900 shifted ops in the VC9 891 schedule); whole shifts are absent. Do not read it as the
  set of shifted ops. `cpsat_fix_check.py --target-model M.pb` takes a target's primary values
  from another export's hint instead (exact, same variable names). A first fixed-891 check that
  used the JSON returned INFEASIBLE for that reason; it is not a result.
- OR-Tools 9.15 Python: `IntVar.proto.domain` is a pybind container; `domain[-1]` returns 0 instead
  of the last element. Index with `len(d) - 1`. pip OR-Tools 9.15 has no binary parse on the
  wrapped `CpModelProto`; go through text format (`cpsat_proto_ops.to_solver_model`).

## 3. Proposal: a staged whole-program solve (before coding)

Target: at 16 rounds, CP-SAT returns a schedule shorter than its greedy start, from a collapsed
hint (VC9 stagger 8, 932) as well as from a good one (VC9 plan, 891). Each restriction is
labelled **D** (dominated: argument or proof) or **H** (heuristic: a debt, results are "optimal
for the restricted model").

### Stage C: coarse shape (new, owned by cpsat-search)

Decides what the greedy's stagger / groups-in-flight / priorities decide today, as CP-SAT
variables.

- **Blocks.** The 13,203 ops are partitioned into blocks (group, round, phase); the unit-op DAG
  inside a block is fixed. Per block: work per engine (load, flow, store, non-shiftable VALU,
  shiftable vector ops, native ALU lanes), internal critical path L, scratch words it holds while
  in flight. Blocks without a group (setup, constants) form their own blocks.
- **Time buckets** of B cycles (B = 8 or 16; ~60 to 120 buckets at 891 cycles). Time-indexed
  aggregate variables x[block, bucket, class] >= 0 (integer counts), allowed only in the
  block's window [start, start + span]; start[block] integer with precedence
  start[succ] >= start[pred] + lag (lag from the inter-block edges' latencies).
- **Capacity per bucket**, exact as counts: load <= 2B, flow <= B, store <= 2B,
  VALU ops (non-shiftable + shiftable kept on VALU) <= 6B, ALU lanes (native + 8 x shifted)
  <= 12B. The shift decision is an aggregate count per bucket (item 3 of the brief: no lane
  variables at this stage).
- **Scratch per bucket**: sum of words of blocks in flight <= 1,535 (block-level liveness;
  over-approximates the fine liveness).
- Objective: makespan bucket, then the sum of finishing buckets of the last round (pushes the
  staircase tail of the 932 together; section 1).
- Relation to the fine model: a **relaxation** in capacity (counts per bucket, not per cycle)
  and an approximation in liveness and in-block span (H: the span cap and block lags are
  modelling choices). So Stage C is a guide, not a bound; cpsat-bounds can turn a version
  without the span cap into a valid lower bound (bucket relaxation of the fine model).
- Size: ~32 x 16 x 4 blocks x ~10 buckets of window x ~5 classes = ~100k small integer vars at
  B = 8; at B = 16 about half. Prototype in Python on the op graph from the scheduler JSON
  (dep_ids, engines, source_info); measure solve time first at 4r/b64, 6r/b64.

### Stage C -> fine: hints and domains instead of the +15 cap

- **Hint**: realise the coarse plan with the existing greedy, keyed by the coarse start buckets
  (per-group offsets replace the hand-set stagger: the solver chooses them). The greedy only
  realises the choice; its schedule is the fine-stage hint (complete, feasible by construction
  of the greedy). Needs one Rust change: a per-group (or per-block) priority offset input to the
  wavefront key.
- **Domains**: op window = coarse bucket window +/- margin M (**H**), replacing greedy + 15
  (**H**, measured to exclude the 891 from the 932 hint: section 2.1). Unlike the +15 cap, the
  margin is centred on CP-SAT's own coarse plan, and the coarse plan can be re-solved from any
  incumbent (iterate: fine incumbent -> re-aggregate -> coarse -> new windows).
- Kept: horizon guard (**D**), energetic ASAP/ALAP from the horizon, not from the cap (**D**,
  Z3 `RB*`), `checked` symmetry (**D**, proved orbits) instead of `declared` (**H**; it also
  searched 8-17 cycles worse at 4r/6r b64, docs/CPSAT_CONFIG_ABLATION.md section 10).

### Fine stage: search

- Portfolio without the LP workers that spend the whole budget replaying the hint at 16 rounds
  (`--cpsat-ignore-subsolvers`, docs/CPSAT_FEATURE_SURVEY.md item 1; config only, no model
  change; not yet measured at 16 rounds).
- External LNS on the full model (`scripts/research/cpsat_lns.py`): suffix neighbourhoods (the
  collapse is in the tail), time windows with the after-block shifted by one delta, and
  **group neighbourhoods** (free the ops of 2 to 4 groups over all rounds, others pinned), which
  move one group relative to the others: the stagger move that windows cannot make.
- Lane variables: `--cpsat-lane-model sorted-pinned` (**D**, Z3 proofs in
  verification/lane_model.py). Aggregating 8 lane intervals into two variable-demand intervals
  on consecutive cycles (split shift) is **H** unless proved (element-wise lane precedences
  differ); propose to measure, not adopt.

### Idle scalar-ALU lanes (finding of section 1)

- As an **objective term** in Stage C (inherent: buckets with spare ALU capacity and shiftable
  work available are penalised by the makespan) and as a secondary LNS acceptance criterion
  (accept equal-makespan moves that lower idle lanes before the tail).
- As a **redundant row** (owned by cpsat-bounds): makespan >= (W + I_min) / 7.5 with W the fixed
  vector-op-equivalent work and I_min a proved lower bound on idle lanes in the start-up ramp and
  the tail (from critical paths of the first and last blocks).

### Split of work

| Item | Owner |
|---|---|
| Stage C model, block partition, coarse -> hint realisation, coarse -> domains, iteration loop | cpsat-search |
| Fine-stage portfolio config, external LNS (suffix / window / group), collapsed-hint experiments | cpsat-search |
| Stage C as a valid lower bound (bucket relaxation without span caps), idle-lane ramp row, energy rows, root LP | cpsat-bounds |
| Proofs: lane aggregation (if pursued), `checked` symmetry at 16 rounds, dominance of any pruning | cpsat-bounds (Z3), with cpsat-search supplying the model rows |
| Rust: per-group priority offset input to the wavefront greedy; op-domain input to the CP-SAT model (replaces the cap) | cpsat-search, with a build slot |

### Order and acceptance

1. Measure the cheapest items first on the exported VC9 models (slot S): LNS-only portfolio and
   `cpsat_lns.py` suffix/group neighbourhoods, open model, from the 932 hint. If they already
   cross 932 -> < 932, report it; Stage C is still needed to reach 891 from 932.
2. Stage C prototype at 4r/b64 and 6r/b64 (reduced rung): must match or beat the best known
   greedy/CP-SAT there before 16 rounds.
3. 16 rounds: Stage C from the 932 hint; acceptance = CP-SAT kernel < 932 (and the stretch goal
   <= 891), PROVED, PASSED, strict upstream; from the 891 hint, < 891.
