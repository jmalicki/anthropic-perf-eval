# Packing scalar instructions issued on different ticks

The physical rescheduler can trace a vector reader's eight lanes to their last scratch writers. If all eight are scalar binary instructions with the same opcode and consecutive destinations and operands, CP-SAT may issue one vector instruction for the group. Selecting the group synchronizes its clocks. Leaving it unselected preserves each scalar instruction's independent date. Processing each bundle's reads before committing writes handles same-cycle scratch reuse. The solver checks the original precedences and engine capacities. Optional groups that share a scalar instruction cannot both claim it.

## Two reduced optima

The independent fixture adds eight pairs of input words. The input calendar splits the eight producers across two ticks. A vector store observes all eight results. A second set of additions or broadcasts competes for one of the arithmetic ports. Physical replay checks all memory and scratch against the scalar source on both simulators using randomized scratch inputs, and directly checks the eight wrapping sums.

| Competing work | Original scalar | Forced vector | Open CP-SAT |
| --- | ---: | ---: | ---: |
| 17 independent scalar additions | 3 | 2 | 2, vector |
| 12 independent vector broadcasts | 2 | 3 | 2, scalar |

The first scalar arm requires 25 ALU slots at a rate of 12 per tick. The second forced arm requires 13 VALU slots at six per tick. In every arm, producers must precede the store. All six optima were proved and physically replayed. Each had a budget of one deterministic unit, one worker and seed zero. [Receipts](controls.json)

## Full table program

The input is the 885-cycle scratch reallocation of the zero-copy D7 staging program. The program uses 511 tree words as workspace and returns the reference Values on both supported layouts. It has 554 matching groups at vector readers. The older same-date detector finds 35 octets on the same tape. Those are separate candidate sets. The archived source makes the experiment reproducible without building the upstream research stack. [Upstream producer](https://github.com/jmalicki/anthropic-perf-eval/pull/801) · [Test input](table-885.json.gz)

The forced calendar replaces 20 groups, including 18 originally split across ticks. This balances aggregate ALU and VALU demand at 10,410 and 5,205 issues. The open model offers all 554 groups. It may retain independent scalar clocks at every site. These three full solves keep the original physical scratch addresses and use audited union-of-layouts memory dependencies. They allow only the scalar-to-vector direction of the experiment. All three accept the source calendars as hints.

| Full fixed-scratch arm | Incumbent | Proven bound | Consumed deterministic units |
| --- | ---: | ---: | ---: |
| Original | 885 | 884 | 2.780482 |
| Forced 20 groups | 885 | 884 | 3.047017 |
| Open 554 groups | 885 | 884 | 3.856343 |

All three used one worker, seed zero and a requested limit of two deterministic units. OR-Tools overshot that limit by different amounts before returning. Each returned calendar passed symbolic comparison against the source on both layouts. [Solver receipts](full.json)

After selecting the 20 groups, rescheduling with fresh scratch allocation yields **884 cycles**. The resulting tape fits in 1,536 words, peaks at 1,170 live scratch words and preserves 145,031 reaching scratch reads. It matches the source's whole written memory symbolically and in concrete replays on both layouts, seeds 123 and 9241. On that final physical graph, 1,533 LOADs each require at least 117 ticks after issue. Two LOADs issue per tick, giving a bound of 117 + ceil(1533/2) = **884**. With this floor and the feasible hint, CP-SAT proved **884 / 884** at 0.014165 deterministic units with zero branches. This proves the final schedule's optimum for its fixed representation, assignment and memory dependencies. On the graph with scratch reuse constraints removed, 1,711 LOADs require 21 trailing ticks, giving **877**. [Reallocation receipt](allocation.json) · [CP-SAT optimality receipt](closed.json) · [Sparse load-tail certificate](https://github.com/jmalicki/anthropic-perf-eval/pull/802)

## Which groups were already available in the ordinary compiler?

The ordinary 883-cycle native compiler and this physical pass see different stages of the program. Mapping all 18,355 physical issues back to their SSA owners identifies 714 groups at vector readers. Of these, 686 originated as native vector operations. The native scheduler had already chosen scalar issue for those, including 429 split over several ticks.

The other 28 groups each draw on eight distinct scalar XOR definitions at rounds 4, 6, 8 or 15. The current scratch assignment forces a positive precedence path between two members of each group. They cannot issue together while those relations hold. Removing scratch reuse edges removes all 28 path contradictions. That relaxation still needs a compatible physical allocation. This separates missing instruction choices from choices the ordinary compiler already had and helps locate a potential improvement in how it assigns scratch around packet selects. [Ownership census](native.json) · [Ordinary native export](../native-issue-hint-full/README.md)

## Reproduction

From the repository root, use the project Python environment and a fresh output directory. Run each CP-SAT command in the repository's S slot.

```sh
export PYTHONPATH=.
study=docs/research/vectorize-scalar-users
python "$study/controls.py"
python "$study/full.py" "$study/table-885.json.gz" "$RUN/full" --budget 2
python "$study/fuse.py" "$study/table-885.json.gz" "$RUN/fused.json" --limit 20
python "$study/reallocate.py" "$RUN/fused.json" "$RUN/retimed.json"
python "$study/full.py" "$RUN/retimed.json" "$RUN/closed" --budget 2 --arms original
python "$study/native.py" "$NATIVE_KERNEL" "$NATIVE_SCHEDULE"
```
