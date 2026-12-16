# Native pooled issue rows

Whole-kernel pooling now runs by default alongside [startup, drain and terminal store bounds](../../ALTERNATIVE_GROUPS.md#pricing-startup-and-drain-capacity). This study predates the change. Its driver uses `--debug-ablation` to preserve the original whole-calendar comparisons. The study's `--pool-flow-weight 0` selects the arithmetic-only ablation. The generator's `--cpsat-pooled-issue-flow-weight` accepts positive prices only.

For each participating engine `e`, its active unit issue intervals
give `W_e <= C_e M`, where `M` is the original makespan. The new row
adds these inequalities with nonnegative weights. Signed presence is
normalized before summing. A shifted vector contributes either one
VALU issue or a full vector of ALU issues, so the shift literals cancel
from the pooled arithmetic rows. The exact maps charge shared operations
once and leave exterior reservations to their original cumulatives.

## Matched full open model

The [graded 883 source](../r5-joint-bias.md) offers all 150 original and
added groups throughout. Both new arms preserve the existing floor
formulation and the complete 883 hint. Each uses native OR-Tools
9.15.9999, one worker, seed zero, and four deterministic units.

| Mode | Incumbent / bound | Variables | Rows | Consumed deterministic time |
|---|---:|---:|---:|---:|
| Existing engine_load | 883 / 866 | 76,222 | 357,528 | 4.001030029 |
| Stock floor | 883 / 867 | 76,228 | 357,529 | 4.001043864 |
| Floor plus arithmetic pooling | 883 / 867 | 76,228 | 357,530 | 4.000285685 |
| Floor plus arithmetic pooling and FLOW weight 4 | 883 / 876 | 76,228 | 357,531 | 4.000613818 |

Removing the named pooled rows from either new export recovers the
entire exact stock-floor protobuf, including its original hint,
variables, and constraints. Both selected assignments lower to the
same 883 tape and pass native dataflow plus both ABIs at seeds 123 and
9241. The default-off export is byte-identical to the original, and
its complete native fixed replay also passes.

The arithmetic row has 579 nonzero presence coefficients and capacity
60 per tick. The FLOW-weighted row has 762 and capacity 64. Both cancel
3,816 shift terms that occur in the separate engine counts. The
arithmetic-only row retains the stock bound on this source. The
additional FLOW-priced row exposes the resource trade and raises the
observed bound by nine cycles at the same budget. The native pooled
form uses the full exact per-engine maps. The separate
[whole-calendar study](whole-service.md) derives its smaller charged
subset from exported clock implications.

## Initial bound and incumbent

The native logs report the bound at `initial_domain` and accept the
883 incumbent as `complete_hint` before search. They give no deterministic
timestamp for the bound event. On the same exports in standalone
OR-Tools 9.15.6755, the two-unit controls stop UNKNOWN before either
event. With a four-unit cap and stop-after-first-solution enabled, the
first incumbent callbacks report:

| Source | Bound at the first incumbent | First incumbent | Consumed deterministic time |
|---|---:|---:|---:|
| Stock floor | 867 | 883 | 2.192517487 |
| Floor with pooled FLOW weight 4 | 876 | 883 | 2.198784823 |

Each callback supplies an upper endpoint for reaching both the bound
and the incumbent in that matched standalone run.

The reduced test checks 16 selector/horizon cases at ALU/VALU/FLOW
capacities 3/2/2, with a paid exterior ALU reservation outside makespan.
Each feasible original case also fixes all original solver variables
before checking the strengthened model. It exercises cancellation
and declines a missing engine capacity, a negative price, and integer
overflow. The CLI regression checks the default price and rejects
nonpositive prices in both argument parsing and native tuning.

Use the repository solver lease and the native extension for these
commands. Use the `expanded` input from the [source export commands](../r5-joint-bias.md#reproduction),
and supply new output paths.

```sh
study=docs/research/joint-bias-model
python "$study/build.py" expanded "$scratch/pooled-arithmetic" --pool-flow-weight 0
python "$study/build.py" expanded "$scratch/pooled-flow4" --pool-flow-weight 4
PYTHONPATH=.:packages/cpsat_lab python "$study/fix_groups.py" \
  "$scratch/expanded" "$scratch/pooled-flow4" "$scratch/first-hint" --first-hint
```

[Exact native pooling receipts](native-pooling-receipt.json)
