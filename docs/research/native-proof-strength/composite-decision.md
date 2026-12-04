# Full native 882-cycle decision with 13 certified rows

The composite preserves the original optimizer's 71,133 variables, every original constraint, its makespan objective, and its original hint. It appends 13 unconditional inequalities. The row manifest independently reconstructs and checks the ancestor model digests, including the common rows in the antecedent formulations. [Exact rows and ancestor digests](composite-rows.json)

| Source proof | Added rows |
| --- | ---: |
| Global arithmetic and vector service | 2 |
| Scalar and joint priced service | 2 |
| First arithmetic mode | 3 |
| Mandatory LOAD fan deadlines | 4 |
| Weighted landmark and first-LOAD timing | 2 |

The source proof families come from the same immutable solver export. The LOAD fan rows constrain four original clocks and the landmark rows describe the first mandatory LOAD and the optional vector workload. The service rows use original makespan, shift, and mode variables. [Global service](global-service.md) · [Priced service](priced-service.md) · [First issue](first-issue.md) · [Mandatory LOAD fans](../native-load-fans/README.md) · [LOAD landmark proof](https://github.com/jmalicki/anthropic-perf-eval/pull/586)

The unconditioned two-row model has SHA-256 `402f122fb34bb4265325059e72d8b5540af86cd4affa47e6def7d10c14e858d6`. The unconditioned composite has SHA-256 `441af34937e323c82aaa837b73b71c5c0654f6e8b31aaff79017ea846713e0ac`.

## Matched decision

Both arms use the same complete, source-verified 883-cycle hint with 905 shifts. It changes two original coordinates from the archived hint. The `shift_878` bit goes from 0 to 1 and the shift count goes from 904 to 905. The assignment passed exact replay against the original source and the complete composite before either solve. [Verified warm donor](../native-middle-shifts/README.md)

The experiment appends the same makespan cap `M ≤ 882` in each arm and runs satisfaction with one worker, seed zero, default linearization and hint settings, and 64 requested deterministic units. The original objective was checked to have no restricting domain before removal. The donor is a hint, so every original mode, store date, and shift decision remains free.

## Reproduce

From the repository root in the project OR-Tools environment:

```sh
study=docs/research/native-proof-strength
out=$(mktemp -d)
PYTHONPATH=packages/cpsat_lab:. python -m scripts.build_slot run --slot S \
  --who native-composite-h882 --purpose 'Compare two and thirteen certified rows' --minutes 22 -- \
  python "$study/composite_decision.py" "$study/native-control.pb.gz" \
  docs/research/native-middle-shifts/donor-905.json.gz "$study/composite-rows.json" "$out"
```

To export the original-objective composite with the verified 905-shift hint, replace the final output directory with an unused binary file path and pass `--export-only`.
