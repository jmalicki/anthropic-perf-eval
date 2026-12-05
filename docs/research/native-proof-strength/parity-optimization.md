# Unrestricted optimization with producer parity

The earlier [root probes](../native-k5-startup/producer-groups.md) ask what survives propagation under a makespan cap of 882. They clear the objective and hint and stop at the root. This separate experiment keeps the original unrestricted makespan objective, all original clock domains and choices, and the verified 883 hint. Both arms include the certified weighted-service row and producer count definitions; the candidate adds the parity extension.

| Arm | Status | Incumbent | Bound | Deterministic units | Branches | Conflicts | LP iterations |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | FEASIBLE | 883 | 882 | 64.001001 | 25,165 | 1 | 69,389 |
| Parity | FEASIBLE | 883 | 882 | 64.001886 | 23,509 | 0 | 72,474 |

Each arm used OR-Tools 9.15.6755, one worker, seed zero, linearization level two and a limit of 64 deterministic units. Limit checks can overshoot: these arms exceeded the request by 0.001001 and 0.001886 units respectively. The public best-bound callback reported only 882 in each run. Neither arm closed the gap or found a better incumbent. Branches and LP iterations describe this pair, not a general speed or search-tree equivalence claim. [Baseline receipt](parity-optimization-baseline.json) · [Parity receipt](parity-optimization-lifted.json)

To check source identity, original objective, hint and domains, and both recorded model digests without solving:

```sh
python docs/research/native-proof-strength/parity_optimization.py --check
```

The check reconstructs the recorded inputs; it does not independently reproduce the solver results. To rerun the two searches, use the shared solver slot and a fresh output directory:

```sh
python scripts/build_slot.py run --slot S --who parity-optimization --purpose 'matched parity objective' --minutes 60 -- \
  python docs/research/native-proof-strength/parity_optimization.py --run-dir /tmp/parity-optimization-new
```

A newly found solution better than 883 is checked against both the augmented and original models and saved separately. A run stopped externally before its deterministic limit is incomplete and must be reported with consumed deterministic time when available.
