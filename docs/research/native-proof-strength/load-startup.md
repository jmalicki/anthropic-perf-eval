# The first mandatory LOAD at 882 cycles

On the full native graph, every 882-cycle schedule places the mandatory LOAD `c1` in the first three ticks. Its deadline gets earlier as more optional vector instructions are selected. Write L for the LOAD tick and K for the sum of the 323 original optional vector presence bits.

| K | Latest possible L at 882 |
| --- | ---: |
| 0 or 1 | 2 |
| 2 or 3 | 1 |
| 4 or 5 | 0 |

These are necessary conditions. The source Boolean definitions independently exclude K = 1. Two new linear constraints on the original variables express the result at every source makespan M.

```text
M − L ≥ 879
15M − 2L − K ≥ 13225
```

At M = 882, the second inequality becomes `2L + K ≤ 5`. In a matched root comparison the existing two service rows and four LOAD-capacity rows reported L in [0,44]. Adding the two inequalities tightened it to [0,2] with every instruction choice and store date free. In a second comparison we selected one shared subtract and three of its FMA consumers, leaving the remaining choices free. The new rows fixed L = 0. Both root probes returned UNKNOWN in each arm, with zero branches. Deterministic work was 0.196482 / 0.196492 in the free case and 0.282315 / 0.282321 in the four-choice case. [Paired root reports and startup witnesses](load-startup-root.json.gz)

With the original objective and complete 883-cycle hint, both arms returned FEASIBLE with incumbent 883 and bound 882 at a matched 16 deterministic units. The six-row control used 19,958 branches and 24,364 LP iterations. The eight-row candidate used 19,852 branches and 24,616 LP iterations. Both reported zero conflicts. The tighter LOAD domain has yet to improve the full objective result. [Matched optimization receipt](load-startup-optimization.json.gz)

## How much work follows L

The [weighted workload checker](weighted_landmark.py) follows signed and guarded inequalities twice, once relative to the LOAD and once relative to makespan. It finds 21,969 mandatory arithmetic lane units that must start between L+1 and M−2 inclusive. For each vector-or-eight-scalar group it also checks the vector issue and each individual scalar lane. If a lane and its complementary vector both lie inside the window in their respective modes, that lane contributes one guaranteed unit. These 3,816 source groups supply 30,472 further units in the window. The total is 52,441 irrespective of which modes the optimizer picks.

A tick supplies at most 12 scalar issues and six vector issues worth eight lanes each. Packing the 52,441 units alone proves M−L ≥ 877, so the following windows are disjoint. At L+1 and L+2, the eligible issues for this workload provide at most 11 then 12 scalar starts, and zero then three vector starts. The checker lets the scalar and vector alternatives compete independently for their respective capacities when calculating this upper bound. That gives at most 47 weighted lanes. In the last three ticks the proved terminal STORE geometry allows at most 64 compulsory weighted lanes. The intervening ticks provide at most 60(M−L−6). Thus 52,441 ≤ 47 + 60(M−L−6) + 64, giving M−L ≥ 879 after integer rounding. [Terminal service and original source](global-service.md)

The separate `build_weighted_optional` entry point also charges the 256 optional vector issues that satisfy the selected window. Each has a source-proved final distance of at least 36 ticks and falls before the drain. Including their possible releases leaves the two-tick head ceiling at 47. The matched models above use the constant weighted row.

## How much work precedes tick five

At M = 882 there are 874 ticks after the first five and before the final three. Total compulsory demand is 52,655 lanes. Each optional vector adds eight, and source-relative closure shows that none can issue in the drain. Some can issue in the first five ticks. Let P count compulsory lanes issued in these five ticks, and E the optional vector issues actually starting there. The physical middle capacity and the 64-lane drain upper bound require P + 8E − 8K ≥ 151.

The [five-tick projection](load_startup.py) retains the source Boolean encodings, the guarded clock implications and all five issue capacities. It admits the restriction of every native schedule satisfying the branch conditions. Delaying the LOAD and maximizing P + 8E − 8K gives the following exact upper bounds with one worker. Every maximizing assignment is replayed on the projected constraints.

| Assumed LOAD tick | Assumed K | Maximum net lanes | Deterministic units |
| --- | --- | ---: | ---: |
| L ≥ 3 | 0–5 | 146 | 0.429501 |
| L ≥ 2 | 2–5 | 139 | 0.411688 |
| L ≥ 1 | 4–5 | 143 | 0.490717 |

Each upper bound is below the necessary 151. Together with the previously proved 60M−8K ≥ 52877, these three exclusions give the table above. The older row also gives M ≥ 882. At M = 883, M−L ≥ 879 and the older row give L ≤ 4 and K ≤ 12, hence 2L+K ≤ 20. For every additional tick, the upper bound on L increases by one and the integer upper bound on K increases by at most eight. Consequently 2L+K ≤ 5 + 15(M−882) for all M ≥ 883. This extends the 882-cycle constraint to every horizon without adding a cutoff flag. The regression checks this integer implication using Z3. [Global workload proof](global-service.md)

## Transfer to a second compiler export

The reserve compiler graph with the alternative shallow-address choice has an independently emitted 884-cycle hint. Running the same weighted checker on this export gives 52,433 downstream lane units, 47 units of head service and 64 in the drain. This also proves M−L ≥ 879. The optional version charges 256 selected vector intervals, all finishing before the drain. The original 884-cycle assignment replays with both inequalities. [Compiler export recipe](https://github.com/jmalicki/anthropic-perf-eval/pull/564)

With only makespan capped at 882 and all original instruction choices free, the original reserve graph reported L in [0,678] at the root. One optional weighted row reduced the range to [0,3]. Both probes stopped UNKNOWN with zero branches, using 0.197276 and 0.197031 deterministic units respectively. The five-tick mode-dependent inequality was measured on the first export only. [Reserve input hashes, workload counts and root report](load-startup-reserve.json.gz)

## Reproduction

Use the original native export in this directory and the four-row binary from the [mandatory LOAD fan study](https://github.com/jmalicki/anthropic-perf-eval/pull/575). The checker verifies both digests and builds the shared comparison baseline with six prior constraints. Each output path must be fresh.

```sh
study=docs/research/native-proof-strength
export PYTHONPATH=packages/cpsat_lab:.
python -m scripts.build_slot run --slot S --who load-mix --minutes 8 \
  --purpose 'compare full native LOAD timing at the root' -- \
  python "$study/load_startup.py" "$study/native-control.pb.gz" "$scratch/native-load-four.pb" \
    "$scratch/load-mix.json.gz" --root 2
```

Use `--export` for the original-objective candidate binary or `--optimize 16` for a matched native optimization report. Run the focused regressions with `python -m pytest -q tests/test_native_weighted_landmark.py`.

For the second compiler export, run `python "$study/weighted_landmark.py" "$scratch/reserve.pb" "$scratch/reserve-load.json" --root-budget 1` in the solver slot. It replays the complete source hint on both augmented models and runs the root comparison for the optional row.
