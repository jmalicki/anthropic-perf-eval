# Comparing native CP-SAT warm starts on the same packet graph

The packet enqueue study found 530- and 504-cycle native R9 builds for two packet layouts and an 883-cycle full reserve build. The best policy changes by layout. [Native packet enqueue study](packet-enqueue-sensitivity.md)

Each pair below rebuilds one emission with two greedy policies on compiler revision `9638c830`. In the CP-SAT pipeline, policy-only greedy bounds and split-shift hinting keep the native issue cycles and lane clocks. The solver can change SelectChoice, ConstChoice, and VALU shift decisions. A precedence-neutral horizon, disabled greedy-relative ALAP cap, simple precedence tightening, and disabled declared symmetry rows and scratch tightening keep the comparison independent of the input calendar. The native scratch constraint remains enabled.

## Matched runs

| Fixture | Native policy | SSA ops | Split vectors | Native and CP-SAT makespan | CP-SAT bound | Consumed deterministic time |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| R9 linear | Wavefront, reserve, split | 7,144 | 100 | 779 | 515 | 2.00475 |
| R9 linear | Wavefront, reserve, synchronous | 7,144 | 0 | 530 | 515 | 2.00029 |
| R9 two-hop | Wavefront, reserve, split | 7,125 | 81 | 617 | 499 | 2.00047 |
| R9 two-hop | Wavefront, when-full, split | 7,125 | 285 | 504 | 499 | 2.00071 |
| R16 full reserve | Wavefront, reserve, split | 12,027 | 553 | 883 | 878 | 2.09114 |
| R16 full reserve | Wavefront, reserve, synchronous | 12,027 | 0 | 901 | 878 | 2.09114 |

Across the four builds of each fixture, the exported SSA is identical after excluding cycle assignments. Within each pair, clearing only `solution_hint` leaves byte-identical CP-SAT protos. The exports reproduce every native op cycle and each shifted lane clock, including whole-vector shifts. The hinted values and singleton domains cover every model variable.

Each solve used one worker with a configured deterministic budget of 2. All six accepted complete feasible hints and returned those makespans. The solver's deterministic batches account for the small differences in consumed time. No wall-clock backstop fired. Every native and CP-SAT result passed symbolic dataflow replay against the emitted SSA, reference simulator validation, and sampled memory-frame validation on both header layouts.

These measurements establish that the compiler can start from the best of the tested policies without changing the feasible set of each controlled model. The outcomes at this budget come from the incumbents. Finding further improvements, or estimating the benefit of a two-policy portfolio over more solver time, needs a separate experiment.

## Reproduction

Build the CP-SAT extension in a build slot. The commands show the R9 linear pair. Use `r9-two-hop` with `wavefront when-full` and `r16-reserve` with `wavefront synchronous` for the other pairs. The reproduction CLI streams the scheduler JSON and model to compressed files.

```sh
packet_evidence=$(mktemp -d)
uv run --locked python scripts/build_slot.py run --slot any-build \
  --who packet-hint-build --purpose 'Build CP-SAT extension' --minutes 4 -- \
  ./scripts/build_scheduler_rs.sh --release --features cpsat

for policy in wavefront synchronous; do
  uv run --locked python scripts/build_slot.py run --slot any-build \
    --who packet-hint-native --purpose 'Validate native packet hint' --minutes 3 -- \
    uv run --locked python -m scripts.research.packet_cpsat_warm_start \
      run r9-linear "$policy" --greedy --out "$packet_evidence"
  uv run --locked python scripts/build_slot.py run --slot S \
    --who packet-hint-solve --purpose 'Solve model with native packet hint' --minutes 5 -- \
    uv run --locked python -m scripts.research.packet_cpsat_warm_start \
      run r9-linear "$policy" --dtime 2 --out "$packet_evidence"
done

uv run --locked python -m scripts.research.packet_cpsat_warm_start \
  compare r9-linear --out "$packet_evidence"
```
