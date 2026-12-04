# Search diagnostics on the full 882-cycle decision

On the full #569 model with its three service rows, disabling CP-SAT linearization changed the search substantially. All three arms exhausted a 32-unit deterministic budget and returned UNKNOWN. The larger search tree with linearization disabled establishes a change in search behavior. The feasibility of the 882-cycle schedule remains open. [Source formulation](priced-service.md)

All arms use one worker and seed zero. The conditioned model has SHA-256 `7e431703ea7f84db68467dd9228c71439fdf7cf4888f86c514fdbe196d058144`. Only makespan is fixed to 882. Every original variable, constraint and value in the complete 883-cycle hint remains present. The initial and presolved model fingerprints agree across arms, and the default repeat exactly reproduces the recorded #569 counters. [Model and solver receipts](priced-linearization-receipt.json)

| Solver setting | Deterministic units | Branches | Conflicts | Restarts | Integer propagations | LP iterations | LP cuts |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Default | 32.005181 | 10,492 | 7 | 0 | 9,066,612 | 70,910 | 148 |
| Linearization level 0 | 32.000088 | 609,052 | 337 | 4 | 87,474,187 | 0 | 0 |
| Hint conflict limit 0, LP enabled | 32.004189 | 53,315 | 158 | 1 | 55,193,878 | 61,056 | 212 |

The 51 logged presolve counters sum to approximately 1.196112 deterministic units in each arm. The solver's task table credits the main subsolver with 30.81 units at the default and zero hint conflict limits and 30.80 with linearization disabled. The latter counters include model loading and hint-guided work as well as regular search. OR-Tools logs phase boundaries but provides no separate deterministic totals for the hint and regular search here. [OR-Tools v9.15 subsolver implementation](https://github.com/google/or-tools/blob/v9.15/ortools/sat/cp_model_solver.cc#L1037-L1109)

The hint-limit arm preserves the original hint and changes its conflict allowance from the default of ten to zero. Native stdout logged the hint-search and regular-search markers consecutively. It also logged 1.11243 deterministic units in worker-load probing before the hint marker. Read-only stack samples observed default LP propagation inside `QuickSolveWithHint` and zero-limit LP propagation inside `SolveLoadedCpModel`. The level-zero arm also reached regular integer search. The samples locate work in individual phases and the aggregate solve counters cover all phases together. [OR-Tools v9.15 hint search setup](https://github.com/google/or-tools/blob/v9.15/ortools/sat/cp_model_solver_helpers.cc#L1739-L1777)

## Reproduce

```sh
study=docs/research/native-proof-strength
out=$(mktemp -d)
PYTHONPATH=packages/cpsat_lab:. python -m scripts.build_slot run --slot S \
  --who native-priced-linearization --purpose 'Compare default and disabled LP' --minutes 16 -- \
  python "$study/priced_linearization.py" "$study/native-control.pb.gz" \
  "$study/priced-full-decision.jsonl" "$out"
```

Run the same command with a new output directory and `--experiment hint` to reproduce the zero-limit arm and capture its native phase log. The default control is shared by both comparisons. The hint-limit arm enables native stdout for the local subsolver log. This changes logging only.
