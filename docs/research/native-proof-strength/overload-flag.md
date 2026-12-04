# Native H882 cumulative overload checker

Enabling CP-SAT's cumulative overload checker did not improve either of two full native H882 decisions at four deterministic units. All four solves returned `UNKNOWN`; none found a schedule or proved infeasibility. The models keep the complete 883-cycle source hint and all native choices. The `makespan == 882` query is common to each pair; the hint is outside that query. The stronger model additionally has the [three source-certified service rows](priced-service.md), and its conditioned hash matches the prior [#569 decision](priced-linearization.md).

| H882 source formulation | Overload checker | Deterministic units | Branches | Conflicts | Integer propagations | LP iterations |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Original | default off | 4.001262 / 4 | 8,719 | 7 | 8,112,458 | 13,525 |
| Original | enabled | 4.001314 / 4 | 8,719 | 7 | 8,112,458 | 13,522 |
| Three service rows | default off | 4.000736 / 4 | 8,719 | 7 | 8,118,679 | 13,487 |
| Three service rows | enabled | 4.001432 / 4 | 8,719 | 7 | 8,118,679 | 13,487 |

Each pair has identical model bytes, domains, constraints, hint and objective removal. All four use OR-Tools 9.15.6755, one worker, seed zero and a four-unit deterministic budget. The only parameter changed within a pair is `use_overload_checker_in_cumulative`. Constructing and verifying the source-derived service rows consumed a separate 0.437039 deterministic units. There is no elapsed-time speed claim: deterministic accounting need not reflect the wall cost of every scheduling propagator. [Full receipt](overload-flag-receipt.json)

## Applicability and limits

The original source has 33,770 ALU intervals (30,531 optional), 6,500 VALU (4,139 optional), 1,667 LOAD, 95 STORE, 882 FLOW and 11,999 scratch intervals. The initial solver logs report all six cumulatives with 54,913 intervals. After presolve they report five cumulatives with 54,031 intervals: the 882-interval difference matches the capacity-one FLOW cumulative. The archived log parser recovered no search-phase markers. Branches and conflicts may also be reported during probing, so those counters alone do not establish that normal search began.

The [OR-Tools v9.15 cumulative loader](https://github.com/google/or-tools/blob/v9.15/ortools/sat/cumulative.cc#L242-L279) registers `CumulativeEnergyConstraint` when `use_overload_checker_in_cumulative` is true. Unlike timetable edge finding, this registration has **no interval-count cap**. The loader may instead convert an entirely disjunctive cumulative or drop a trivial one. The surviving native cumulatives show that the setting is relevant to the presolved model, but the archived logs do not establish that the main solver loaded them or invoked the checker. Standard logs do **not** report per-propagator invocation or deductions. Presolve itself may also run additional propagators regardless of the main solver flag, and is not an off control for that stage.

This is one seed and one deterministic budget for the original graph and its three-row strengthening. The near-identical reported search counters do not show that overload checking is universally ineffective, nor do they settle H882. Timetable edge finding is a different hypothesis: it is off by default and requires raising its default 100-interval size threshold to cover the large native cumulatives.

## Reproduce

Run from the repository root under slot S. The fresh output directory contains the aggregate receipt and individual arm receipts. This rebuilds the source certificates as well as running all four arms.

```sh
scratch=$(mktemp -d)
PYTHONPATH=packages/cpsat_lab:docs/research/native-proof-strength:. python -m scripts.build_slot run --slot S --who native-overload-flag --minutes 18 --purpose 'compare H882 cumulative overload checking' -- python docs/research/native-proof-strength/overload_flag_ablation.py --out "$scratch/run" --budget 4
```
