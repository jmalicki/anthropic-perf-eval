# Scratch renaming for the full-batch R8 donor

The [864 donor closure with its output adapter](full-batch-donor-r8.md) reads the original frozen 16-round header and produces all 256 values after eight rounds. This study keeps its 9,730 instructions, their engines, their scratch producer for each operand, and the donor's public memory contract. Scratch addresses and issue clocks can change.

| Memory ordering and scratch model | Cycle result |
| --- | ---: |
| Scratch read-after-write edges alone, arbitrary renaming | At least 458 |
| Scratch read-after-write and observed memory conflicts, arbitrary renaming | At least 459 |
| Scratch read-after-write and broad symbolic memory order, arbitrary renaming | At least 469 |
| Scratch read-after-write and finite address footprints, arbitrary renaming | At least 459 |
| Emitted tape with physical scratch allocation and finite address footprints | 495 |

The observed order uses the conflicts that occur on frozen inputs 123 and 9241. All 913 LOAD issues have at least two cycles of tail under this graph. They need 457 LOAD issue cycles. The broad symbolic lift retains unresolved aliases. The existing frozen frame interpreter independently derives finite address footprints and separates tree reads from index writes. That model preserves 35,843 memory edges compared with 109,127 in the broad lift. The bound of 469 applies only to the broad ordering. The native 468-cycle control also preserves the compiler's stronger protected frame. [Native matched control](https://github.com/jmalicki/anthropic-perf-eval/pull/483)

## Excluding 468 cycles under the broad symbolic order

At a 468-cycle horizon, 403 FLOW instructions must issue in ticks 0–403. The one remaining slot in this interval can take at most one of 30 other FLOWs with windows that cross the boundary. The checker considers each of those 30 as the sole possible early issue. Deferring all 30 is covered by every case.

For each case, the checker propagates the new releases through scratch read-after-write and lifted memory edges, using deadlines from the same graph. In 29 cases, 16 LOAD issues must fit in ticks 406–409. In the remaining case, 17 must fit in ticks 453–456. Both windows admit eight LOAD issues. The proof adds no scratch reuse edges or allocation constraints. It relies on alias edges that disappear when the finite address footprints prove separation.

## Physical witness

For the witness, the allocator uses scratch lifetimes at the new clocks. It keeps the original reuse order inside each component tied by contiguous operands and places those components into the 1,536 physical scratch words. The busiest half-tick has 1,145 live words. The checker verifies the reaching issue and lane for all 73,256 operand reads. The finite footprint analysis checks that every STORE targets a fixed set of words. Loads depend on the latest possible conflicting stores, including any word in a vector load's footprint. The schedule retains the original relative order of same-tick conflicting stores. The source adapter and the resulting physical tape produce the same full final memory on seeds 20,000–20,063. All 256 observed values also match the frozen reference.

The source adapter instruction SHA-256 is `182fdf7b12eb0d334e19d469f24b51110eebd4a16ba14fbad77217d9f7771225`. The 495-cycle tape has instruction SHA-256 `9b1d5bac4bf2f2b899ad444cd21d2991bccf96903b4913540936e0d7a79293ce`.

Holding the 495-cycle tape's physical allocation fixed adds scratch reuse constraints. A dependency path in that graph gives a 490-cycle floor. The interval between the 459 floor and the 495 witness still contains the native 468-cycle control.

## Deterministic retiming controls

Both checks used OR-Tools 9.15.6755, one worker, and two requested deterministic units. The backend can exceed the requested budget before it checks for a stop.

| Solver model | Consumed deterministic time | Result |
| --- | ---: | --- |
| Fixed physical allocation, starting at 495 cycles | 2.9748693547 | Feasible at 495, lower bound 493 |
| Free scratch with finite memory order, target 468 | 2.0000665955 | Unknown, no calendar |

The fixed-operand solver emitted a second 495-cycle tape which passed the same 64-input replay. Its instruction SHA-256 is `bde7ebd81e769c99fe4bc466d8b90287216f82d4191d20037dee8b8b37f3da43`. The 493 lower bound applies to that fixed-allocation solver model. The free-scratch check leaves the comparison with native 468 open.

## Small-prefix comparison

In the [published three- and four-round ladder](round-prefix-fixed-instruction.md), 32 of 36 native calendars run strictly below the reported donor relaxation bounds, two equal the bounds, and two are above. Those bounds allow scratch and memory renaming by dropping the corresponding reuse edges. The fixed-scratch comparison has 33 strictly faster native calendars, one match, and two slower calendars. The two counts cover the published 8- and 32-item prefixes.

## Replay

Obtain the [public tape](public-kernels/README.md). The command rebuilds the adapter, replays the bound, and verifies the physical output before writing it. The output JSON retains `rounds: 16` for the input header and records `round_prefix.output_after_rounds: 8`. Use the prefix replay in this command to verify it. The ordinary full-kernel grader would instead expect 16-round output.

```sh
python -m scripts.research.r8_renamed_donor artifacts/public-kernels/864.kernel.json \
  --out /tmp/renamed-r8.kernel.json
```

The optional solver checks use one worker and report consumed deterministic time. For a paired comparison with two deterministic units per check, add `--deterministic-time 2 --fixed-deterministic-time 2` and run the command under solver slot S.
