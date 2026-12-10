# CP-SAT primal search: diagnosis (December 2026)

The 16-round VC9 stagger-8 export starts at 929 cycles. Its greedy justification pass rejected
all 20 candidates for exceeding scratch capacity. The default ALAP cap then excluded the
known 891-cycle schedule on the same graph. With the cap off and the LP-heavy workers removed,
CP-SAT reached 928 in one wall-clock-limited run. The 928 schedule remains a model solution.
Fixing the complete 891-cycle target in the uncapped stagger-8 model succeeds, including
its scratch, encoding and shared-subtraction constraints (section 2.2).

The separate VC12 891/932 comparison shows where the cycle gap comes from: idle scalar-ALU
lanes during startup and a long tail as groups finish at different times. The sibling
`cpsat-bounds` study covers lower bounds and optimality proofs.

Tags: **[M]** measured (command given), **[P]** proved (argument or solver OPTIMAL/INFEASIBLE),
**[C]** conjectured. "Optimal for the restricted model" is written whenever a heuristic
restriction (ALAP cap, declared symmetry rows) is active.

Prior results not repeated here: docs/CPSAT_CONFIG_ABLATION.md (makespan-only objective helps;
nothing else moved the makespan at budget 20; the warm start dominates), section 10 of it
(`--cpsat-symmetry-rows none` beats `declared` by 8 to 17 cycles at 4 and 6 rounds / batch 64
with the makespan-only objective), docs/CPSAT_FEATURE_SURVEY.md (in a separate 16-round run with a
1,314-cycle hint, seven LP-heavy workers spent their first task replaying the hint and LNS ran
14 times), docs/WINDOW_OPTIMALITY_PROBE.md
and docs/STARTUP_WINDOW_PROBE.md (full-model rolling passes on the 1,012 / 1,033 kernels: every
window proved, 0 saved).

## 1. VC12: scalar-ALU utilization at 891 and 932 cycles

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

In the 891 schedule groups 24 to 31 finish within 12 cycles (869 to 881). In the 932 schedule
their finishes span 69 cycles (853 to 922). The last group starts 13 cycles earlier but takes
280 cycles from first to last op versus 226 in the 891 schedule. This is consistent with the
wavefront key continuing to favor earlier groups. When few groups remain, the work left is
latency-limited and scalar lanes idle. Advancing their progress can require changing the schedule
before the tail.

## 2. Heuristic restrictions confine the model to the hint's neighbourhood

| Restriction | Status | Argument |
|---|---|---|
| Horizon `max(greedy makespan + 20, ...)` | **dominated [P]** | Every schedule longer than the greedy one is beaten by the greedy schedule, which is in the model. Removing the guard loses no optimum. |
| ALAP cap: latest cycle = greedy cycle + 15 | **heuristic** | Not a dominance argument. See 2.1. |
| `declared` symmetry rows (`sym_ord`, `sym_lex`) | **heuristic** (BUGS.md: not justified by a proven symmetry) | `checked` rows are proved (verification/group_symmetry.py). |
| Energetic ASAP/ALAP (`resource_bounds.rs`) | proved within the horizon (Z3 `RB*`) | But computed from the capped ALAP, so it inherits the cap. |

### 2.1 The cap built from one greedy point excludes the others [M]

`scripts/research/cap_superset_check.py HINT.ssa.json TARGET.ssa.json` (arithmetic, no solve):

| Greedy-only reference | Target | ops the cap excludes | slack needed to admit the target |
|---|---|---:|---:|
| VC12: stagger 9, 932 | VC12: stagger 10, 891 | 602 | 436 |
| VC12: load-key, 934 | VC12: stagger 10, 891 | 842 | 455 |
| VC12: stagger 8, 892 | VC12: stagger 10, 891 | 2,792 | 61 |
| VC9 recipe (13,203 ops): stagger 8, 932 | VC9 plan point (stagger 9), 891 | 731 | 444 |
| VC9: alu-key, 941 | VC9 plan point, 891 | 530 | 459 |

(VC12 rows: `artifacts/integration_vc12/...`, VC9 rows: `artifacts/integration_vc9b/...`, both in
`~/src/ape-wt/w2-int2`; the VC9 plan kernel is the frontier 891, `~/.cache/anthropic-perf-eval/frontier/891/VC9_plan_justify10.*`.)

Relative to the VC12 932-cycle schedule, the 891 schedule has 8,553 ops earlier, 692 at the same cycle and
3,957 later; 602 of the later ones are beyond the cap (413 of them setup ops with no group).
These counts apply the cap to greedy-only issue cycles. Section 2.2 checks the domains of
the exported VC9 model against its 891 target. An optimality claim or bound with the cap
active is scoped to the restricted model.

### 2.2 The exported VC9 models: the collapse is justification blocked by scratch [M]

Exports (model build only): `cpsat-bench/r16-vc9-s9/{cap15,open}.pb` (hint = VC9 plan point) and
`r16-vc9-s8/{cap15,open}.pb` (stagger 8), `scripts/research/export_891_arm.sh`; sha256 in
`cpsat-bench/r16-vc9.SHA256SUMS`. 75,086 variables, 404,048 constraints, 13,203 ops. From the
export logs (CP-SAT pipeline greedy, policy-only bounds, split-shift hint):

| point | greedy | after `--greedy-justify 10` | justification candidates | CP-SAT hint |
|---|---:|---:|---|---|
| stagger 9 (plan) | 932 | **891** | 3 checked, 1 rejected for scratch | 891, complete and feasible |
| stagger 8 | 929 | 929 | **20 checked, 20 rejected for scratch** (peak 1,602 > 1,536 words) | 929, complete and feasible |

The VC9 stagger-9 justification pass saves 41 cycles. The stagger-8 pass saves zero because
all candidates exceed 1,536 scratch words. The separate greedy-only build reports 932 for
stagger 8 (section 2.1); the CP-SAT export uses 929. This motivates searching for schedules
that compact while respecting scratch capacity.

**Cap control.** The historical JSON-based checker reported 1,175 late primary values in
`cap15`, none in `open`, and no violations among 70,965 unconditional linear rows.
Regeneration reproduces those counts. That JSON reports split shifts only. Reading all
issue, shift and lane values from the target proto instead gives **2,799** values outside
the capped domains. Across all variables, including auxiliaries, the count is **3,108**.
The largest primary exclusion is 429 cycles in both comparisons.

**Fixed-target feasibility [P].** The two regenerated open models have identical ordered
constraint protos (404,048), variable names by index (75,086), assumptions and objectives.
The 891 target proto supplies 75,079 hint values. The other seven variables
have singleton domains. Every target value lies in the stagger-8 open model's domains.
Fixing the full vector includes the 147 shared-subtraction cycles as well as all shift,
select, constant and scratch decisions. With declared symmetry intact, CP-SAT returned
`OPTIMAL` at 891 on the **fully fixed** model and reproduced every value. This supplies a
feasible point at 891 for the original open stagger-8 model. Its unrestricted optimum
and the search time needed to discover 891 from its own 929 hint remain open.

**Native replay [M].** The regenerated stagger-9 greedy kernel matched the pinned file SHA-256
`a8249743b5723ca182112a97808df5e11fa52556292a279ec346492b26403a7d`.
Strict upstream correctness and speed checks returned 891 cycles, and the frozen-seven-word
memory frame held. This replay covers the known target kernel. The 928 search incumbent
has separate provenance and still needs lowering and replay.

**Reproduction.** Start in this study checkout with a clean source worktree at
`325799d6` and its release-mode, CP-SAT-enabled scheduler extension
(`sh scripts/build_scheduler_rs.sh --release --features cpsat` from that worktree).
Set `SRC` to its absolute path and `PY` to the absolute path of its Python interpreter.
The locked Python dependencies include pip OR-Tools 9.15.6755. Run each command below
in its own process so the Rust scheduler and pip OR-Tools load separately.

```sh
set -eu
STUDY=$(pwd -P)
test "$(git -C "$SRC" rev-parse HEAD)" = "$(git rev-parse 325799d6)"
BENCH=$(mktemp -d)
BENCH=$(cd "$BENCH" && pwd -P)
git show f920d5e3:docs/studies/stage1-graded-891-plan.json > "$BENCH/plan.json"
"$PY" -c 'import json, sys; print(json.dumps(json.load(sys.stdin)["build_options"]))' \
  < "$BENCH/plan.json" > "$BENCH/options.json"
PP=$("$PY" -c 'import pathlib, scheduler_rs; p=pathlib.Path(scheduler_rs.__file__); print(p.parent.parent if p.name=="__init__.py" else p.parent)')
PY="$PY" OPTS="$BENCH/options.json" sh "$STUDY/scripts/research/export_891_arm.sh" "$SRC" "$PP" "$BENCH"
"$PY" "$STUDY/scripts/research/cpsat_fix_check.py" "$BENCH/r16-vc9-s8/open.pb" \
  --target-model "$BENCH/r16-vc9-s9/open.pb" --solve --full-hint --expected-makespan 891
```

The last command verifies the complete assignment against the stagger-8 model, with all
constraints retained. It requires only the two model protos. It certifies model feasibility;
the following native control independently regenerates and replays the pinned kernel from
the same recipe. Run this block with the same shell variables:

```sh
(
  cd "$SRC" || exit 1
  PYTHONPATH="$PP" "$PY" - "$BENCH" <<'PYCODE'
import hashlib, json, sys
from pathlib import Path
from scripts.research.greedy_neighbourhood import build_one

out = Path(sys.argv[1])
plan = json.loads((out / "plan.json").read_text())
pin = plan["incumbent"]
row = build_one(plan, plan["build_options"], 16, out, "native", pin["address_encoding"])
assert row.get("proved") and row.get("passed") and row.get("cycles") == 891, row.get("error")
assert hashlib.sha256(Path(row["kernel"]).read_bytes()).hexdigest() == pin["kernel_sha256"]
PYCODE
) && PATH="$(dirname "$PY"):$PATH" sh "$SRC/scripts/check_upstream.sh" --strict --kernel "$BENCH/native.kernel.json"
```

| Regenerated proto | SHA-256 |
|---|---|
| stagger 8, open | `0c9666861574547a74517e22ecedfdc2e2c62e0a743cfb04b0221f20f37dd60d` |
| stagger 9, open | `563a7d7b21ce96778808ed9aa650bb8262233597ebec2b293c40070c99dad763` |
| stagger 8, cap 15 | `1f7ed0213126739d5dc7120155be35b046dc571a7ee638b88939855b756cfd03` |

### 2.3 The tested VC12 tail window saved zero cycles [M, w9-cfg-verify]

One window [700, end) (W = 400, reduced model `restrict_to_window`, ~8.9k of 13.2k ops kept,
encodings free, symmetry rows none, policy-only greedy bounds, deterministic time 30, 2 workers;
VC12 recipe at bb443fde), everything before cycle 700 pinned:

| run | warm start | status | saved | bound |
|---|---:|---|---:|---:|
| plan point (stagger 9), cap lifted | 905 | FEASIBLE | 0 | 898 |
| R15-16+R4-8 arm, stagger 8, cap lifted | 905 | FEASIBLE | 0 | 898 |
| plan point, cap kept | 905 | FEASIBLE | 0 | 864 |
| 891 point (stagger 10), cap lifted | 906 | FEASIBLE | 0 | 898 |

All kernels PROVED and PASSED. With the cap lifted and the first 700 cycles pinned, the
incumbents are within 7–8 cycles of the restricted model's bound. This supports studying
startup and group order. The VC12 window-probe path starts at 905/906. The corresponding
greedy-only results are 932/931/891, and the separate VC9 export hints are 891 and 929.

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
- **Bounded LNS-only run on the regenerated VC9 stagger-8 open model.**
  `cpsat_plain.py MODEL --preset lns-only --seed 0 --workers 4 --dtime 2 --wall 60 --log`
  accepted the 929 hint at 23.59 seconds (1.832 deterministic time), with bound 886.
  Six graph/random LNS calls closed their neighbourhoods with zero improvements. The
  scheduling-specific neighbourhoods received zero calls. The run returned FEASIBLE at
  929 after 60.3 seconds (1.94 deterministic time). The 3,000-second no-LP experiment
  had a different budget, so these runs do not isolate a portfolio effect.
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

Target: at 16 rounds, CP-SAT returns a validated kernel shorter than its greedy start, from
both VC9 export hints (stagger 8 at 929 and the plan point at 891). Each restriction is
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

- Portfolio without the LP-heavy workers observed replaying the hint in the earlier 16-round
  run (`--cpsat-ignore-subsolvers`, docs/CPSAT_FEATURE_SURVEY.md item 1). The VC9 result in
  section 2.6 combines this setting with lifting the cap. Its individual contribution remains
  unmeasured on VC9.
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

1. From the verified open VC9 stagger-8 model’s own 929-cycle hint, compare the LNS-only portfolio and `cpsat_lns.py` suffix/group
   neighbourhoods against no-LP under matched budgets. Record the model variant, incumbent
   trajectory, bound and stop condition.
2. Stage C prototype at 4r/b64 and 6r/b64 (reduced rung): must match or beat the best known
   greedy/CP-SAT there before 16 rounds.
3. 16 rounds: Stage C from the 929 hint; acceptance = CP-SAT kernel < 929 (and the stretch goal
   <= 891), PROVED, PASSED, strict upstream; from the 891 hint, < 891.

## 4. Stage C and the two-stage runner measured on current main (December 2026) [M]

Acceptance step 2 above, at 2 and 4 rounds, batch 64. Neither staged pipeline beats the
single-stage solve. Stage C itself had two bugs that made it exclude valid schedules (fixed
separately, #941 and #942).

**Setup.** The fine model is exported by the production pipeline at `3829eaa15` with the
shaped greedy and the emission options of the best kernels:
`--greedy-barriers none --greedy-priority wavefront --greedy-split-shift --pressure-inflation-threshold 0.95 --merge-hash-stages --index-form mirrored --cached-select bits --cpsat-split-shift-hint --cpsat-greedy-bounds policy-only --cpsat-objective makespan`.
The reference schedule is the greedy one: 52 cycles at 2 rounds, 105 at 4 rounds. Model sha256
prefixes: `5c86fe9f44faa62c` (2r) and `993bd54d85153c85` (4r).

Every arm runs `cpsat_plain.py` (preset `prod`, 4 workers, interleaved, pip OR-Tools 9.15) at
the same total deterministic budget D and seed, through `scripts/research/staged_bench.py`:
- `single`: the full model for D.
- `two-stage`: the no-scratch relaxation (`make_variant --variants no-scratch`) for d1, then the
  full model hinted with that solution for D minus what stage 1 used.
- `coarse`: Stage C (bucket 8, radius 3, d1, 1 worker), then `apply_windows restrict`
  (margin M), then the windowed full model for the rest.

Results are model solutions, not lowered kernels. Interleaved batches overrun the budget, so
"det to target" (from the incumbent trajectory, stage 1 included) is the fair column.

| Instance (hint) | Arm | Makespan, seeds 0 / 1 / 2 | Det to the common target | Total det | Peak RSS |
|---|---|---|---|---:|---:|
| 2r (52), D = 5, d1 = 1 | single | 40 / 40 / 40 | 1.06 to 1.13 (to 40) | 6.1 | 0.7 GB |
| | two-stage | 40 / 40 / 39 | 2.74 to 3.16 | 7.7 to 8.2 | 0.7 GB |
| | coarse, margin 8 | none (UNKNOWN) | — | 9.8 | 0.65 GB |
| | coarse, margin 16 | 40 / 40 / 40 | about 10 | 10.1 | 0.7 GB |
| 4r (105), D = 20, d1 = 2 | single | 83 / 87 / 82 | 11.9 to 19.6 (to the seed's worst) | 20.5 | 1.8 GB |
| | two-stage | 85 / 86 / 85 | 17.1 to 19.2 | 20.2 to 21.0 | 1.7 GB |
| | coarse, margin 16 | none (UNKNOWN) | — | 24.6 | 1.7 GB |

The 2r coarse rows were measured before and after both fixes with the same outcome. The 4r
coarse row is after them (before them it was also UNKNOWN). With 30 deterministic units the 2r
margin-8 windowed model still has no solution. The two-stage runner's no-scratch stage reaches only
104 at 4r in its 2 units. Peak RSS is per process, the largest of the arm's steps.

**Model size.** Stage C is small: 1,900 variables and 3,801 constraints (2r), 4,707 and 8,897
(4r). It solves in 0.1 to 1.2 deterministic units and 0.2 to 0.3 GB. Neither staged arm makes
the fine model smaller, which is what the solve pays for (variables / constraints after
presolve):

| Model | 2r | 4r |
|---|---|---|
| full | 2,186 / 8,265 | 4,824 / 17,871 |
| no-scratch (two-stage, stage 1) | 1,904 / 7,982 | 4,116 / 17,098 |
| windowed, margin 16 | 2,186 / 7,998 | 4,824 / 16,354 |

**Why the coarse arm fails.** `apply_windows` narrows domains and drops every hint value
outside them. At 2r, margin 8, that is 329 values. The windows exclude 57 of 290 issue cycles of
the hint and 23 of 290 of the 40-cycle solution. The fine solve therefore starts with no feasible
assignment and does not find one. The step the design depends on, realising the coarse plan as a
complete hint with the greedy keyed by coarse block starts ("Stage C -> fine" above), was never
built.

**Bugs found (both excluded valid schedules).**
1. Bucket length `len_k <= M - B*k` with `len_k >= 0` forced `M >= B*(K-1)`. The plan could
   never beat the reference by B cycles or more: "OPTIMAL" at 48 (2r) and 104 (4r). With the fix
   (#941) the plans are 31 and 74. The fine CP-SAT bounds are 33 and 69; the best fine
   incumbents are 39 and 82.
2. ConstChoice was offered only load and flow, not the ALU-derived encoding. The 4r 82-cycle
   solution was INFEASIBLE in Stage C with `--check`, because its first bucket has 17 constants
   and 8 loads against 16 + 8 slots. With #942 it passes `--check`.

**Where Stage C can still exclude optima (not a relaxation).**
- Block windows: reference ± radius buckets (H).
- Scratch: a block's internal peak comes from the reference schedule. A cross-block value is
  charged from its defining block's start to its last reader block's end (H).
- A shifted op's 8 lanes, and the second op of a multiply-add select, are charged to the op's own
  bucket. A split shift or an FMA that straddles a bucket boundary is mis-charged.
- Select cost per block is `round(mean ops per select)`.

Valid as written: the capacity counts (after #942), the critical-path rows, the block lag rows
(`head + 1 + tail`) and the unit-latency op-time rows. The ASAP/ALAP rows are valid for the fine
model, which itself carries the greedy + 15 cap.

A proved relaxation needs four things:
- drop the windows and the scratch rows, or replace the scratch rows with a liveness lower bound;
- let lanes and the FMA's second op fall in the adjacent bucket;
- charge each select its exact cost;
- a Z3 check that the embedding of any fine schedule satisfies every row, as `verification/makespan_rows.py` does for the makespan rows.

Even then the coarse optimum is a bound or an early stop. Windows centred on a plan that is
optimistic by about 8 cycles (74 against 82) are too tight to contain a fine schedule.

**Reading.** Stage C as built does not shrink or speed up the fine solve. The two-stage runner's
relaxation is not easier enough to pay for its first stage. The model reduction measured
elsewhere comes from pinning choices: with encodings fixed, a 16-round W = 50 window drops
to zero optional intervals and proves OPTIMAL in 0.3 units, against 10-unit timeouts with them
free (local pipeline pilot, `pilot/l5-experiment`). Retiming with the hint's choices fixed
reaches 88 where the open model stays at 134 (docs/research/native-proof-strength/fixed-implementation-retiming.md).
Pinning is a restriction: it gives up the optimum it excludes (55 against 53 on the sorted
3-round export).

Reproduce (each step in its own process; about 2 and 5 minutes):

```sh
S="--greedy-barriers none --greedy-priority wavefront --greedy-split-shift --pressure-inflation-threshold 0.95 \
   --merge-hash-stages --index-form mirrored --cached-select bits --cpsat-split-shift-hint \
   --cpsat-greedy-bounds policy-only --cpsat-objective makespan"
for R in 2 4; do
  CPSAT_EXPORT_MODEL=build/staged/r${R}b64.pb uv run generate_ssa_kernel.py --rounds $R --batch-size 64 $S \
      --cpsat-deterministic-time 0.3 --cpsat-workers 1 --output-json build/staged/r${R}b64.sched.json --no-validate
done   # the measured 2r export used 0.01 and 8 workers: same model and hint, the reference JSON differs in 25 cycles
uv run python scripts/research/staged_bench.py build/staged/r2b64.pb build/staged/r2b64.sched.json \
    --dtime 5 --d1 1 --seeds 0,1,2 --margin 16 --work build/staged/r2 --out build/staged/r2.json
uv run python scripts/research/staged_bench.py build/staged/r4b64.pb build/staged/r4b64.sched.json \
    --dtime 20 --d1 2 --seeds 0,1,2 --margin 16 --work build/staged/r4 --out build/staged/r4.json
uv run python -m scripts.cpsat_model_sizes stats --presolve --markdown build/staged/r2b64.pb \
    build/staged/r2/two-stage-s0.s1.pb build/staged/r2/coarse-s0.windowed.pb   # and the 4r counterparts
```

The margin-8 rows: the same `staged_bench.py` command with `--arms coarse --margin 8`.
