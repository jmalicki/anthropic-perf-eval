# Five-round B32 native optimum at 79 cycles

The original five-round B32 native model has an optimum of 79 cycles. Its original constraints and objective are sufficient to prove optimality with the replayed 79-cycle assignment supplied as a hint. [Solver receipt](optional_pair_optimum_receipt.jsonl) · [Verified assignment](optional-pair-native-witness/witness.json.gz)

| Query on the original export | Result | Deterministic units | Branches | Conflicts |
| --- | --- | ---: | ---: | ---: |
| Append only `makespan ≤ 78` and retain the original objective and hint | INFEASIBLE | 0.00000022 | 0 | 0 |
| Optimize the uncapped original with the complete 79-cycle hint | OPTIMAL, objective and bound 79 | 0.761783 | 1,215 | 10 |

The uncapped optimization reported its first incumbent at 0.014359 deterministic units. The final assignment passed exact replay against the original export. The two queries use one OR-Tools 9.15.6755 worker, seed zero, linearization and probing levels of two, interleaved randomized search, and an eight-unit deterministic budget each.

Run the proof from the repository root in the project OR-Tools environment.

```sh
PYTHONPATH=packages/cpsat_lab:. python -m scripts.build_slot run --slot S \
  --who native-b32-optimum --purpose 'Check the original B32 optimum' --minutes 4 -- \
  python docs/research/native-proof-strength/optional_pair_optimum.py
```
