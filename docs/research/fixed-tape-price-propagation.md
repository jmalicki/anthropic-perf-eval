# Conditional resource prices for fixed-tape retiming

The fixed-tape retimer can use a resource price to narrow issue domains even when the price leaves the target horizon open. Pass `--cpsat-price-cutoff-budget N` with one or more `--cpsat-price-certificate` arguments. The default zero budget retains the existing makespan precheck. The budget counts conditional integer flow solves and is separate from CP-SAT's deterministic time.

An event `(job, t)` means that the job issues at or before tick `t`. The weighted checker represents changing prices as costs of such events. It projects the actual fixed graph's timing implications onto those events, including all implications incident to the selected probes. It first checks one minimum cut, then pins each probe to the opposite of that cut. When an independently checked integer flow puts the opposite branch above priced capacity, every feasible schedule must choose the indicated side. Each proof records the physical operation indices represented by its zero-lag group.

The retimer accepts a conditional proof only when the certificate covers the active hard horizon, and applies the same movement-radius and encoding checks as the makespan precheck. It intersects the resulting bounds, propagates both directions of the fixed dependence DAG, and checks for empty domains before constructing CP-SAT. Its JSON reports the graph and price digests, tested and proved cutoffs, opposing branch costs, and the counts of narrowed and newly fixed issue domains. Tests exhaustively compare small graphs against feasible priced calendars and exercise incompatible horizon and jointly contradictory-domain cases.

## Open horizon at 880

The source is the radius-20, gap-2 physical allocation from [the shadow scratch study](shadow-scratch.md). Both arms lift its actual seven- and eight-word memory dependencies, use synchronous projected VALU shifts, and disable CP-SAT hints. The graph has 18,376 instructions and 151,933 timing edges. The reused uniform-gap price is inconclusive at 880. Its minimum priced work is 21,912,423 against 21,914,309 available.

The conditional run checks 1,666 cutoff events and proves 143 of them. The resulting bounds narrow 102 physical operation domains and make six issue ticks fixed. The graph digest in the result is `947acfafef36872f233eca80d79ab88f765d7fdc006aa5df4205270a666d5085`.

| Configured CP-SAT deterministic budget | Control consumed | Conditioned consumed | Both statuses | Both bounds | Both branch counts |
| ---: | ---: | ---: | --- | ---: | ---: |
| 0.25 | 0.256993 | 0.256218 | UNKNOWN | 878 | 0 |
| 1.0 | 1.006665 | 1.022195 | UNKNOWN | 879 | 0 |

The archived trials used one worker, seed 0, and a 240-second wall-clock backstop. All four runs reached their deterministic budgets. The model sizes, bounds and branch counts matched within each pair. The tighter domains left the target open and showed no deterministic CP-SAT speedup.

Reproduce the radius-20 tape as described in the shadow scratch study, then use its emitted kernel and source price in the fixed retimer.

```sh
uv run python scripts/build_slot.py run --slot S --who price-probes-880 \
    --purpose 'fixed-tape conditional resource prices' --minutes 10 -- \
    uv run python -m scripts.reschedule_kernel "$scratch/radius20.json" \
    --both-headers --project-valu-shift --hint none --target-horizon 880 \
    --cpsat-price-certificate docs/research/shadow-scratch/gap3-target880.json \
    --cpsat-price-cutoff-budget 2000 --cpsat-deterministic-time 0.25 \
    --workers 1 --cpsat-time-limit 240 --seeds 0 --quiet --json "$scratch/conditional-880.json"
```

Omit `--cpsat-price-cutoff-budget` for the matched control.
