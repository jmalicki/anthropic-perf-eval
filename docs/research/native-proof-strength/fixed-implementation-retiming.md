# Retiming the implementation chosen by the original compiler hint

These comparisons reschedule the height-4, batch-32, five-round and the height-4, batch-16, sorted three-round exports. Both begin from complete, feasible compiler hints and retain the original SSA graph, constraints, objective, makespan domain and hint. In the fixed arm, every timing variable and the source scratch model remain free to retime the chosen instructions. [Five-round source and physical replay](../cpsat-lab-reduced/README.md) · [Sorted three-round source and physical validation](../cpsat-lab-lane-channel/README.md)

## Identifying the implementation

The driver reads the five original engine cumulatives. Each referenced issue is a unit-demand, unit-duration interval with either unconditional presence or one source Boolean literal. The signed literal identifies the arm. The driver pins each distinct underlying Boolean to its complete source hint value. This fixes the identity of the active intervals, including alternatives that could use the same clock. Pins are unary equalities appended after the original rows.

| Source | VALU-to-ALU | Constant binary | Constant one-hot | Select | Shared subtract | Total pinned | Remaining Boolean copies |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Five-round batch 32 | 179 | 15 | 14 | 44 | 16 | 268 | 16 |
| Sorted three-round batch 16 | 86 | 11 | 21 | 8 | 4 | 130 | 4 |

The checked mode set equals the set of enforcement variable indices across each original protobuf. It is disjoint from the arithmetic coordinates of every interval, including scratch lifetimes. The only remaining unfixed Boolean coordinates have an explicit source equality to one of the pinned modes. Those extra coordinates carry the select latency into precedence rows. The script recognizes membership and equality structure directly and uses variable names only to label the receipt. The original compiler's solution-reading code decodes these mode families to choose scalar shifts, constant encodings, select encodings and active subtract producers. [Backend extraction](../../../scheduler_rs/src/cpsat_scheduler/model.rs)

Removing the equality rows recovers the source protobuf exactly, including the complete hint and the scratch cumulative. The checker verifies the original hint against both inputs and replays each returned incumbent against all original model domains, constraints and resource capacities. It also checks that each fixed-arm result retains the same selected intervals. This comparison leaves scratch lifetime constraints active and reports solver-model feasibility.

## Matched solves

Both arms use Python OR-Tools 9.15.6755 with one worker, seed zero, and eight deterministic units. The solves minimize makespan without a horizon cap. [Machine-readable receipt](fixed-implementation-retiming.jsonl)

| Source | Formulation | Status | Incumbent | Lower bound | Deterministic units | Branches |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| Five-round batch 32 | All choices open | FEASIBLE | 134 | 67 | 8.000095 | 136,748 |
| Five-round batch 32 | Original implementation | FEASIBLE | 88 | 67 | 8.006077 | 111,725 |
| Sorted three-round batch 16 | All choices open | OPTIMAL | 53 | 53 | 0.019476 | 2,640 |
| Sorted three-round batch 16 | Original implementation | OPTIMAL | 55 | 55 | 0.013218 | 1,248 |

The sorted compiler hint has makespan 63. Retiming its instruction selection accounts for eight cycles of improvement. Opening the encoding choices accounts for two more cycles and the solver's 53-cycle witness changes 12 mode bits. The fixed optimum rules out every schedule of makespan 54 or less with the original instruction selection. Both witnesses satisfy the same SSA scheduling export.

The five-round original selection retimes from 134 to 88. A separate fixed-implementation decision query imposes `makespan ≤ 79` and clears the 134-cycle hint. It returns `UNKNOWN` after 8.000012 deterministic units and 110,320 branches. The independent [79-cycle LOAD bound](https://github.com/jmalicki/anthropic-perf-eval/pull/631) applies to the fixed formulation as well, giving a fixed-implementation optimum in 79–88. Whether the selection in the original hint can attain 79 remains open. The [79-cycle assignment with free modes](optional_pair_optimum.md) was established in a separate experiment.

## Reproduce

Run the audit from the repository root. The paired solve uses solver slot S.

```sh
study=docs/research/native-proof-strength
PYTHONPATH=packages/cpsat_lab:. python "$study/fixed_implementation_retiming.py" --audit-only
PYTHONPATH=packages/cpsat_lab:. python -m scripts.build_slot run --slot S \
  --who reduced-fixed-implementation --minutes 4 --purpose 'Retiming the hinted instruction choices' -- \
  python "$study/fixed_implementation_retiming.py" --budget 8
```
