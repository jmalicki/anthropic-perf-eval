# A feasible scheduling hint can exclude the faster schedule

The native model at `e1287806` can cap an operation's latest issue at its greedy issue plus 15 when bound hints are supplied. The resulting feasible set depends on the hint. This workload has a 32-cycle global optimum and a 48-cycle optimum under those deadlines. [Domain construction](https://github.com/jmalicki/anthropic-perf-eval/blob/e12878062a3c208294b00159bf01eb9e570cfb0e/scheduler_rs/src/cpsat_scheduler/model.rs#L824-L845) · [Historical result scope](https://github.com/jmalicki/anthropic-perf-eval/blob/e12878062a3c208294b00159bf01eb9e570cfb0e/scheduler_rs/src/schedule_output.rs#L688)

There are 32 mandatory FLOW instructions. The first set writes 16 independent scalar outputs B0…B15. The second set writes C0…C15 to the lanes of two vectors. A 16-instruction VALU chain starts by reading both complete vectors. Subsequent additions read their predecessor, so the chain requires 16 cycles. All outputs are observed. Both machine implementations run the same ordered instruction graph with sufficient scratch.

An unrestricted schedule issues all C instructions first. While VALU executes the chain, FLOW issues all B instructions. This takes 32 cycles, also the lower bound from the single FLOW slot.

A legal greedy hint issues B first, C second and then the chain, finishing at 48. Under that hint the B deadlines are 15 through 30. For each tick t from 15 through 30, at least t−14 B instructions must already have issued in the first t+1 slots, leaving space for at most 15 C instructions. Earlier prefixes also fit at most 15. The sixteenth C cannot issue until tick 31. Its result is available at tick 32, after which the chain needs all 16 ticks. The original hint attains this lower bound of 48.

The independent checker searches successive horizons using exact dynamic programming on the counts of B and C instructions issued. FLOW can be left-justified because it has no release constraint. Within either class, exchanging two jobs into deadline order preserves the prerequisites of the chain. Both optimal schedules replay on the local and frozen machines, checking every scalar output and every intermediate vector. The comparison is between the two feasible sets for fixed instructions. It uses no CP-SAT implementation.

```sh
PYTHONPATH=. python docs/research/hint-domain-witness/check.py
```
