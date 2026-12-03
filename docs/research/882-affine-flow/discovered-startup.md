# Discovering the 883→882 startup

The compiler recovers 882 from the published 883-cycle physical parent in two solver stages. It first discovers a precedence-valid calendar for the shorter horizon, then selects and places the arithmetic and startup that resolve the remaining FLOW pressure. It uses the ISA, the two benchmark layouts, and deterministic solve budgets.

## Calendar discovery

Every tight dependence gives an implication between decisions to advance its endpoints one tick. The search ranks two families of precedence-closed cuts across the whole tape. It takes the least overloaded cut, preferring fewer affected ticks on a tie. Single-worker CP-SAT then reduces or moves that overload through overlapping windows. A calendar qualifies when it fits the shorter horizon, preserves the parent dependency graph, and has at most one FLOW issue beyond projected capacity. The affine repacker checks the added dependencies, physical issue widths, and memory after encoding.

Starting from the parent alone, 23 window solves used 9.03950615 deterministic units to find the 882-tick calendar with one FLOW excess at tick 109. All 18,323 operation clocks matched the archive when compared after discovery.

## Selection

The pass scans all 846 vector selects at the seeded clocks. It proves each predicate Boolean independently for every lane and represents the two arms as modular affine expressions. All original FLOW encodings remain options. The paired-header pass also offers existing exact arithmetic forms and records every eight-lane constant arm difference. It found 334 constant sites with seven distinct vectors. After charging the select replacement against fixed arithmetic issue, one paid FMA site remains. An additional vector issue needs eight pooled lanes and an available mandatory vector slot.

Startup synthesis can write eight scalar binary results in the same cycle. Each lane may request a different constant. The pass takes one exact expression per lane, using the first available operands in the scalar grammar shared with the constant-splat optimizer. The solver chooses the setup tick and physical eight-word bank. Existing live words cannot be overwritten, and a new FMA reads its resulting words before the next original write. Two users can share a setup. Selected bank lifetimes and both arithmetic issue engines are priced together. The solver also schedules original FLOW jobs with one-port capacity and the original lifted precedence graph. A candidate must pass the full repacker, which adds dependencies for every new scratch operand and verifies the emitted tape. Solver optimality refers to this finite selection model on the supplied non-FLOW clocks.

| Full input or emitted tape | Cycles | ALU | VALU | LOAD | FLOW | STORE |
|---|---:|---:|---:|---:|---:|---:|
| Guarded parent | 883 | 10,441 | 5,272 | 1,654 | 861 | 95 |
| Published vector startup | 882 | 10,489 | 5,269 | 1,654 | 860 | 95 |
| Discovered scalar startup | 882 | 10,489 | 5,268 | 1,654 | 860 | 95 |

The solver selected the difference −6, derived from the live header values 10 minus 16. It placed eight subtractions at tick 2 into scratch words 1296 through 1303, then converted one select at tick 43. Repacking moved 673 FLOW jobs and lowered five vector issues onto ALU. The startup selection solve reached optimality in 0.00220349 deterministic units after calendar discovery. The output passed strict upstream grading and preserved the frame on both headers. Its ordered compact instruction-list SHA-256 is `ed30f1ef65350e86a64df7fc322d54b804145eecb754ef880f72e11f5d12d0a0`.

## Replay

From the repository root, use an unused output path. Both solves take one OR-Tools worker. To inspect or reuse the intermediate calendar, run `scripts.research.constant_issue_search` with `--flow-calendar` and pass the resulting JSON as the optional second positional input to the startup command.

```sh
study=docs/research/882-affine-flow
uv run python scripts/build_slot.py run --slot S --who affine-startup \
  --purpose "synthesize startup and prove emitted physical calendar" --minutes 5 -- \
  uv run python -m scripts.research.discover_affine_startup \
  "$study/parent-883.kernel.json.gz" --calendar-deterministic-time 12 \
  --output /tmp/discovered-882.json
sh scripts/check_upstream.sh --strict --kernel /tmp/discovered-882.json
```

## Choosing scratch by time until reuse

The optional `--prefer-forward-slack` objective first minimizes the number of conversions plus paid setup packages. Among equal-cost choices it maximizes the sum of the intervals from last use to the next mandatory overwrite of each eight-word bank. Earlier setup breaks any remaining time tie. These distances are calculated on the supplied issue seed. A bank with no subsequent write receives the end-of-horizon sentinel. Every original encoding and legal physical base remains selectable.

Enumerating each of the 1,529 possible bases with an element constraint reached a feasible base 1512 with expiry 314 in 5.00949 deterministic units. Grouping all bases with identical next-writer clocks lets CP-SAT select a reuse time first and then choose any physical address belonging to it. This equivalent model proved optimal in **0.09604703 deterministic units**. The last FMA reading the startup value issues at 43. These placements have the same complete 882-cycle score and arithmetic counts.

| Placement | Scalar setup cycle | First word | Earliest subsequent original write | Remaining distance |
|---|---:|---:|---:|---:|
| Original package-cost objective | 2 | 1296 | 56 | 13 |
| Historical temporary | — | 1489 | 269 | 226 |
| Maximum-forward-slack objective | 1 | 1528 | 315 | 272 |

The optimized emission matched an independently constructed tape with compact instruction-list SHA-256 `b6fad912a6017464c66f60380bcd7dad10289426067395ace6cd6627de3bb2d2`. It passed strict frozen grading with the expected frame and complete symbolic memory comparison on both layouts.

For the same measured delta, a separate issue census found no single binary vector expression, no existing scalar −6 to broadcast, and no spare LOAD followed by a broadcast before use. A scalar subtraction followed by a broadcast fits three tick pairs: (1, 2), (1, 3), and (2, 3). Each emitted peer passed strict 882 and both-layout memory proof. Those peers spend nine arithmetic lanes to form the vector constant, compared with eight for the reported model’s independently written scalar lanes.
