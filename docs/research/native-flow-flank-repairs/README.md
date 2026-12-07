# Two attempts to repair the 883-cycle schedule around a translated arithmetic block

The verified 883-cycle S905 donor issues twelve compulsory scalar operations and six vector operations on every tick from 151 through 878. Moving that block one tick earlier also moves deadlines for its FLOW predecessors. A source-derived capacity constraint explains why the unchanged modes cannot support the move. Two changes clear the immediate FLOW deficit. Neither full native search found an 882-cycle assignment or proved its restricted family infeasible. [Shifted FLOW window proof](https://github.com/jmalicki/anthropic-perf-eval/pull/623)

| Native feasibility query | Allowed encoding change | Deterministic time | Branches | Conflicts | Result |
| --- | --- | ---: | ---: | ---: | --- |
| S905, zero optional vectors | One of eleven stock binary FLOW constants changes to LOAD | 12.001951 | 26,613 | 582 | UNKNOWN |
| S907, two optional vectors | One of 256 stock FLOW selects changes to vector FMA, activating its shared producer | 12.001205 | 42,239 | 879 | UNKNOWN |

Both experiments retain the original native constraints. Each moves the donor’s active arithmetic issue clocks at or after 151 one tick earlier and keeps its earlier active arithmetic issues in ticks 0–149. Other engine clocks remain free subject to their native constraints. The FMA and producer introduced by the second arm receive their original source domains and precedences. The reported runs each used one worker, seed 0, linearization level 2, and a 12-unit deterministic budget. They explore different restricted families with different hints and domain bounds. [Recorded inputs and solver counters](receipts.json)

## Changing a constant

In the S905 donor, twelve constant encodings use FLOW. Eleven have a binary LOAD alternative. Switching one leaves eleven constant FLOW issues and keeps the optional vector count at zero. The query holds all other original Boolean decisions at their donor values. For each switch, the builder specializes the signed source constraints and imposes the arithmetic frame. It checks every contiguous interval on each engine: if jobs whose whole date windows lie in an interval already fill it, a different job must stay outside. Alternating the induced date bounds with source precedence propagation gives eleven sets of bounds. The full query uses their coordinate-wise union hull, retains all eleven selectors, and requires exactly one switch. It has 35,050 singleton domains among 71,133 original coordinates and uses a soft hint derived from the donor. [Constant query builder](constant_arm.py)

At 882 cycles both arms are at the vector-service minimum of 905 shifts plus the optional vector count. They must issue 14 vectors in the first four ticks, 20 in the first five, and eight in the final three. The translated S905 tail already supplies eight. The constant experiment checked all eleven modes in separate four- and five-tick necessary projections with the first LOAD at zero. All 22 queries reached their required vector count. Each projection keeps source precedence and all five engine capacities inside its window. [Vector-service proof](../native-proof-strength/vector-startup-w7.md) · [First LOAD at the vector floor](https://github.com/jmalicki/anthropic-perf-eval/pull/613)

## Changing a select

Starting with S905, the second builder sets the original shift decisions for operations 13 and 15 and increments the shift count by two. The resulting S907 assignment passes the complete original 883-cycle verifier. During the repair the 256 FMA selectors, 67 shared producers, and 256 corresponding Boolean aliases remain available. The builder checks the original producer ORs and alias equalities. Selecting exactly one FMA therefore activates exactly one producer, for two optional vector issues. The full search fixes 13,124 late donor arithmetic clocks to their translated dates and confines 2,641 earlier donor arithmetic clocks to the early side of the frame. It clears the donor hint and uses all 256 FMA alternatives. [FMA query builder](fma_arm.py)

An independent static screen checks both new vector issues against the translated field. Each needs a date in ticks 4–878 with spare vector capacity inside its own source window. Of the 256 FMA alternatives, 74 give both the FMA and its producer such a date. All 74 also survive propagation of active source lags and tight Hall intervals on each of the five engines. This leaves open whether their calendars can satisfy all native constraints simultaneously. The full 12-unit run included every original alternative. [FMA screen](fma_screen.py)

## Reproduction

Run from the repository root using its Python environment with OR-Tools 9.15.6755. The default command performs static checks. It verifies the source and donor hashes, replays both full 883-cycle donors, reconstructs the 22 prefix query digests and both measured full query digests, and checks the archived receipt hash.

```sh
export PYTHONPATH=packages/cpsat_lab:.
study=docs/research/native-flow-flank-repairs/replay.py
python "$study"
python "$study" --fma-screen
```

For a fresh run use a new output directory for each arm. The constant command also reruns its 22 one-unit prefix checks and verifies their projected assignments. If a full query returns an 882-cycle assignment, the driver checks both the original model and the restricted query before writing it.

```sh
scratch=$(mktemp -d)
python -m scripts.build_slot run --slot S --who flank-constant --minutes 8 \
  --purpose 'replay the S905 constant repair' -- python "$study" --run constant --output "$scratch/new-constant"
python -m scripts.build_slot run --slot S --who flank-fma --minutes 8 \
  --purpose 'replay the S907 FMA repair' -- python "$study" --run fma --output "$scratch/new-fma"
```
