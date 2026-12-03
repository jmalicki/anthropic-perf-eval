# Scratch renaming for the full-batch R8 donor

The [864 donor closure with its output adapter](full-batch-donor-r8.md) produces all 256 values after eight rounds. This study keeps its 9,730 instructions, their engines, their scratch producer for each operand, and the donor's public memory contract. Scratch addresses and issue clocks can change.

| Memory ordering and scratch model | Cycle result |
| --- | ---: |
| Scratch read-after-write edges alone, arbitrary renaming | At least 458 |
| Scratch read-after-write and observed memory conflicts, arbitrary renaming | At least 459 |
| Scratch read-after-write and broad symbolic memory order, arbitrary renaming | At least 469 |
| Scratch read-after-write and finite address footprints, arbitrary renaming | At least 459 |
| Emitted tape with physical scratch allocation and finite address footprints | 497 |

The observed order uses the conflicts that occur on frozen inputs 123 and 9241. All 913 LOAD issues have at least two cycles of tail under this graph. They need 457 LOAD issue cycles. The broad symbolic lift retains unresolved aliases. The existing frozen frame interpreter independently derives finite address footprints and separates tree reads from index writes. That model preserves 35,843 memory edges compared with 109,127 in the broad lift. The bound of 469 applies only to the broad ordering. The native 468-cycle control also preserves the compiler's stronger protected frame. [Native matched control](https://github.com/jmalicki/anthropic-perf-eval/pull/483)

## Excluding 468 cycles under the broad symbolic order

At a 468-cycle horizon, 403 FLOW instructions must issue in ticks 0–403. The one remaining slot in this interval can take at most one of 30 other FLOWs with windows that cross the boundary. The checker considers each of those 30 as the sole possible early issue. Deferring all 30 is covered by every case.

For each case, the checker propagates the new releases through scratch read-after-write and lifted memory edges, using deadlines from the same graph. In 29 cases, 16 LOAD issues must fit in ticks 406–409. In the remaining case, 17 must fit in ticks 453–456. Both windows admit eight LOAD issues. The proof adds no scratch reuse edges or allocation constraints. It relies on alias edges that disappear when the finite address footprints prove separation.

## Physical witness

For the witness, the allocator uses scratch lifetimes at the new clocks. It keeps the original reuse order inside each component tied by contiguous operands and places those components into the 1,536 physical scratch words. The busiest half-tick has 1,166 live words. The checker verifies the reaching issue and lane for all 73,256 operand reads. The finite footprint analysis checks that every STORE targets a fixed set of words. Loads depend on the latest possible conflicting stores, including any word in a vector load's footprint. The schedule retains the original relative order of same-tick conflicting stores. The source adapter and the resulting physical tape produce the same full final memory on seeds 20,000–20,063. All 256 observed values also match the frozen reference.

The source adapter instruction SHA-256 is `182fdf7b12eb0d334e19d469f24b51110eebd4a16ba14fbad77217d9f7771225`. The 497-cycle tape has instruction SHA-256 `2a69d2c618e19f3f12668832f1d09d3244182be73062d7b90bb32f1d6a33c9a9`.

Holding the 497-cycle tape's physical allocation fixed adds scratch reuse constraints. In that graph, 247 LOAD instructions each have at least 369 cycles of tail, giving a 493-cycle floor. The interval between the 459 floor and the 497 witness still contains the native 468-cycle control.

## Replay

Obtain the [public tape](public-kernels/README.md). The command rebuilds the adapter, replays the bound, and verifies the physical output before writing it.

```sh
python -m scripts.research.r8_renamed_donor artifacts/public-kernels/864.kernel.json \
  --out /tmp/renamed-r8.kernel.json
```

The optional solver checks use one worker and report consumed deterministic time. For a paired comparison with two deterministic units per check, add `--deterministic-time 2 --fixed-deterministic-time 2` and run the command under solver slot S.
