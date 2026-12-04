# Exact threshold objective for native makespan

Let `m` be the original makespan, `[L,U]` its declared domain hull, and `[a,b]` the threshold band.
The encoding adds Boolean variables for `m > h` at every integer horizon `h` from `a` through `b - 1`.
Each Boolean has two opposite linear implications, which together enforce the equivalence.
The residuals are `min(m,a) - L` and `max(m-b,0)`, bounded by `[0,a-L]` and `[0,U-b]`.
The rewritten minimization objective is the sum of the threshold Booleans, the two residuals, and the offset `L`.

| Source makespan | Threshold Booleans summed | Residuals summed | Objective |
| --- | ---: | ---: | ---: |
| `m < a` | `0` | `m - L` | `m` |
| `a ≤ m ≤ b` | `m - a` | `a - L` | `m` |
| `m > b` | `b - a` | `a - L + m - b` | `m` |

For every original assignment the added variables have a unique extension. The original domains and rows remain in their original positions, including sparse makespan domains and feasible makespans above the incumbent. The helper returns the signed index for `m ≤ h` at each band horizon so a caller can use the same Boolean when adding a proved horizon-specific row. It derives any new hint values from the original makespan hint.

## Reproduce

Run these commands from the repository root under solver slot S, with Python OR-Tools 9.15.6755 available. Use the same native model for all four arms. The [reduced scheduler archive](../cpsat-lab-reduced/README.md) includes a backend-replayed 97-cycle schedule. The test checks that its complete assignment extends to a 97-value objective in the threshold model.

```sh
export PYTHONPATH=packages/cpsat_lab:.
study=docs/research/native-proof-strength
source=docs/research/cpsat-lab-reduced/native-model.pb.gz
python "$study/threshold_objective_cases.py"
python "$study/threshold_objective.py" "$source" --budget 4
python "$study/threshold_objective.py" "$source" --budget 4 --core
python "$study/threshold_objective.py" "$source" --budget 4 --band 95 98
python "$study/threshold_objective.py" "$source" --budget 4 --band 95 98 --core
```

The driver uses one worker, seed zero, zero gap limits, and the same deterministic budget in each arm. It records source and solved model digests, the chosen band, the reported incumbent and bound, and consumed deterministic time. It checks the reported objective against the original makespan in each feasible response.

For the full native control use `"$study/native-control.pb.gz"` and band `880 883`. The optional `--certify-native-lower` flag replays the independent 881 cutoff certificate and adds the implied lower bound of 882 without adding an upper bound. Use that flag in every arm of a matched comparison with the certified bound.
