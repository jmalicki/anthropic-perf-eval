# Stage 1 at reduced shapes

## Four rounds, batch 64

The first completed calibration used the packet-free 902 plan at forest height 10, four
rounds and batch 64. Its greedy control ran in 104 cycles. The check with the reduced
891 recipe's feature choices ran in 101 cycles. The calibration predicted a row
bound of 59 and a joint bound of 64 for that check. The built graph gave the same two
bounds, although 11 individual rows differed from their predictions.

The restricted Stage 1 model picked cached-pair-high broadcast and header-read (CP
and HR). It proved its predicted objective of 64 in 0.002918 deterministic time,
within the configured 10-unit Stage 1 budget. This objective uses the calibrated
coefficients. The Stage 2 scheduler solves the emitted graph.

The pick and control used the graded execution and frame-preserving memory contracts.
The CP-SAT scheduler used four workers, all capacity constraint groups, the makespan
objective, policy-only greedy bounds, no greedy ALAP cap and no declared symmetry rows.
Stage 1's offer filter used the `graded` memory-contract setting. The saved native
schedules record the actual frame-preserving memory preset on both header layouts.

| r4-b64 arm | Greedy cycles | CP-SAT cycles | CP-SAT lower bound | Status | Deterministic time consumed |
| --- | ---: | ---: | ---: | --- | ---: |
| Reduced 902 control | 104 | 74 | 64 | FEASIBLE | 100.926 |
| Stage 1 pick (CP + HR) | 102 | 71 | 63 | FEASIBLE | 101.233 |

Both runs had a configured budget of 100 deterministic units. Each interleaved
search finished its last batch above that limit. The built programs passed dataflow
replay and sampled validation. At this budget, the pick's feasible schedule is three
cycles shorter. The lower bounds leave both optima open.

The control model had 4,708 variables, 18,435 constraints excluding intervals and
3,484 intervals. The picked model had 4,649 variables, 18,339 constraints excluding
intervals and 3,403 intervals. The completed control uses the same execution contract
as the pick and calibration. An earlier control inherited the per-yield-wrapped
default from its saved plan and produced a different observed-cycle count.

## Sixteen rounds, batch 32

This calibration also used the packet-free 902 plan at height 10. Every individual
row for the reduced 891 recipe matched the calibration prediction. Both its row
bound and joint bound were 162. The Stage 1 solve picked hash-tail-fold and
header-read (FOLD + HR) at predicted objective 162, proved optimal for the
restricted calibration model in 0.00002801 deterministic units. The built greedy
graphs had joint bounds of 163 for the control and 162 for the pick.

Both native arms used the same execution and memory contracts and solver settings
as the four-round arms. Each run had a configured deterministic budget of 300.

| r16-b32 arm | Greedy cycles | CP-SAT cycles | CP-SAT lower bound | Status | Deterministic time consumed |
| --- | ---: | ---: | ---: | --- | ---: |
| Reduced 902 control | 245 | 236 | 231 | FEASIBLE | 300.201 |
| Stage 1 pick (FOLD + HR) | 247 | 246 | 228 | FEASIBLE | 301.068 |

Both schedules passed dataflow replay and sampled validation. The control produced
a schedule ten cycles shorter at the configured budget despite its one-cycle
higher joint bound. Together with the four-round result, this shows that the
calibrated Stage 1 ranking can differ from the ranking of schedules found by
Stage 2 at the same work budget.

The control model had 9,843 variables, 40,244 constraints excluding intervals and
7,533 intervals. The picked model had 9,827 variables, 40,208 constraints excluding
intervals and 7,522 intervals. Both arms were measured at `90273f50`.

## Reproduce

Use a matching scheduler build and a build slot. Set `shape=r16-b32` for the
16-round experiment.

```sh
shape=r4-b64
uv run python -m scripts.research.stage1_small calibrate --shape "$shape" --out OUT
uv run python -m scripts.research.stage1_small solve --shape "$shape" --out OUT
uv run python -m scripts.research.stage1_small cpsat \
  --shape "$shape" --out OUT
uv run python -m scripts.research.stage1_small cpsat \
  --arm base --shape "$shape" --out OUT
```

The calibration predates the addition of the solver-cost record. The native pick
was measured with the options at `b18a71e9`, and the graded control at `aede452c`.
The runner streams each native CP-SAT solve's log beside its kernel and scheduler
JSON. The plan and calibration artifacts in `OUT` let either arm run independently.
