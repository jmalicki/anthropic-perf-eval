# Stage 1 at reduced shapes

The first completed calibration used the packet-free 902 plan at forest height 10, four
rounds and batch 64. Its greedy control ran in 104 cycles. The check with the reduced
891 recipe's feature choices ran in 101 cycles. The calibration predicted a row
bound of 59 and a joint bound of 64 for that check. The built graph gave the same two
bounds, although 11 individual rows differed from their predictions.

The restricted Stage 1 model picked cached-pair-high broadcast and header-read (CP
and HR). It proved its predicted objective of 64 in 0.002918 deterministic time,
within the configured 10-unit Stage 1 budget. This objective uses the calibrated
coefficients. The Stage 2 scheduler solves the emitted graph.

The native CP-SAT solve for the pick reached a feasible makespan of **71** with a
lower bound of **63**. It used four workers, all capacity constraint groups, the
makespan objective, policy-only greedy bounds, no greedy ALAP cap and no declared
symmetry rows. The configured budget was 100 deterministic units. CP-SAT reported
101.233 consumed, including the interleaved search's final batch, and did not prove
optimality. The initial model had 4,649 variables, 18,339 constraints excluding
intervals and 3,403 intervals. Dataflow proof and sampled validation passed.

The unmodified base plan's CP-SAT control has not run. The reduced-batch 16-round
shape also has no completed CP-SAT comparison. The 71-cycle result establishes an
incumbent for the picked emission at this shape. A pick-to-base comparison needs both
arms at the same solver settings and budget.

To repeat the four-round study with a matching scheduler build and a build slot:

```sh
uv run python -m scripts.research.stage1_small calibrate --shape r4-b64 --out OUT
uv run python -m scripts.research.stage1_small solve --shape r4-b64 --out OUT
uv run python -m scripts.research.stage1_small cpsat --shape r4-b64 --out OUT
uv run python -m scripts.research.stage1_small cpsat --arm base --shape r4-b64 --out OUT
```

The calibration predates the addition of the solver-cost record. The native pick
was measured with the options at `b18a71e9`. The runner writes each actual CP-SAT
solve's log beside its kernel and scheduler JSON.
