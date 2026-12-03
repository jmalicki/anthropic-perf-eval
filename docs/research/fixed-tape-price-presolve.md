# Resource-price presolve in the fixed-tape retimer

`scripts.reschedule_kernel --cpsat-price-certificate PATH` verifies an existing integer resource-price certificate before running CP-SAT. It reconstructs the resource demands and precedence rows from the graph used by that solve. A successful price for horizon `T` allows the solver to start with `makespan >= T + 1`, or reject an explicit smaller target without building the CP-SAT model. The JSON identifies `proof_source: resource_price` for this presolve exit, with zero CP-SAT deterministic time. It also reports the max-flow certificate size and deficit. The flag is repeatable. The retimer tries the supplied horizons in descending order and stops once a verified price makes smaller candidates redundant.

Every operation issued in a schedule of length at most `T` must start between its graph head and `T - height`. The certificate's earlier/later limits must contain each such interval. The verifier reruns on the actual graph, so a saved inequality from a different tape or edge set only applies if it can be proved again. A certificate projected for synchronous VALU-to-ALU shifts is valid when CP-SAT represents those shifts explicitly or with pooled arithmetic capacity. A fixed-engine certificate cannot constrain a model with shift choices. With optional ALU re-vectorization, the projected verifier retains all arithmetic lanes and only counts ALU slots for scalar operations outside every eligible octet. Inconclusive, incompatible and already dominated prices leave CP-SAT search unchanged.

The retimer's `--both-headers` option constructs the union of the seven-word and eight-word benchmark memory dependencies using the existing physical graph lifter. Use it to reproduce prices proved on that union.

```sh
gzip -dc docs/research/881-constant-issue/kernel.json.gz > /tmp/fixed-881-source.json
uv run python scripts/build_slot.py run --slot S --who price-presolve-881 \
    --purpose 'check the 880 target on the fixed 881 tape' --minutes 5 -- \
    uv run python -m scripts.reschedule_kernel /tmp/fixed-881-source.json \
    --both-headers --project-valu-shift --hint original --target-horizon 880 \
    --cpsat-deterministic-time 0.25 --workers 1 --seeds 0 --quiet \
    --cpsat-price-certificate docs/research/881-constant-issue/target-880.json \
    --json /tmp/price-presolve-880.json
```

When a requested target is proved infeasible the retimer exits with status 1 and writes the result JSON. Omit `--target-horizon` to use a verified price as a makespan bound during optimization. Omitting the certificate flag preserves the original solve.

## Matched 881-cycle tape

All five runs use the same pinned tape, both header graphs, the original hint, projected synchronous shifts, one worker and a 0.25 deterministic-unit CP-SAT budget. The full graph has 18,373 operations and 159,535 edges. Its analytic capacity floor is 879 cycles.

| Search | Price | Result | Bound | CP-SAT deterministic time | Branches |
| --- | --- | --- | ---: | ---: | ---: |
| Target 880 | None | UNKNOWN | 879 | 0.250379 | 2,109 |
| Target 880 | Whole-horizon arithmetic lanes | UNKNOWN | 879 | 0.250379 | 2,109 |
| Target 880 | Pinned certificate | INFEASIBLE in presolve | 881 | 0 | 0 |
| Optimize from 881 | None | FEASIBLE at 881 | 879 | 0.250079 | 2,160 |
| Optimize from 881 | Pinned certificate | OPTIMAL at 881 | 881 | 0.018719 | 0 |

The inconclusive price charges unit weight to arithmetic lanes across `[0,880)`. Its minimum priced demand is 52,633 against 52,800 supply, and it leaves the CP-SAT model and deterministic search unchanged. The pinned certificate selects windows on several engines. The verifier checks an integer max-flow witness with 144 varying cutoffs and 237 projected implications, proving 52,583 priced demand against 52,572 capacity. The optimization run uses that same lower bound and leaves the original hint available to CP-SAT. The table records CP-SAT's deterministic work separately from the exact integer proof check.
