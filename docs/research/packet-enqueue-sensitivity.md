# Native scheduling sensitivity of linear and two-hop packets

Recompiling a packet plan under a different greedy policy can change the performance comparison even when the SSA and arithmetic lane count remain identical. For height 8 and batch 256, the best measured R8 schedules were 465 cycles for linear packets and 478 for two-hop. At R9 the best measured schedules were 530 for linear and 504 for two-hop. These runs use the same [packet configurations](terminal-two-hop-packets.md) as the original 582/609 and 779/617 comparisons.

## Matched native builds

The native recipes use the same compiler transforms, memory effects, packet setup, and build shape as their original recipes. Each table row applies the same policy changes to both layouts. A scratch failure means the native build could not assign the schedule to machine scratch. The reported successes passed sampled replay, both-header frame checks, and machine-to-SSA validation. The full reserve tape also has its own [strict validation and fixed-schedule certificate](native-reserve-shift.md).

| Enqueue and encoding | R8 linear | R8 two-hop | R9 linear | R9 two-hop | R16 reserve |
| --- | ---: | ---: | ---: | ---: | ---: |
| Wavefront, reserve, split | 582 | 609 | 779 | 617 | **883** |
| Wavefront, no group admission limit | 582 | 609 | 779 | 617 | 883 |
| Wavefront, stagger 3 | 558 | 614 | 741 | 621 | 959 |
| Wavefront, tail-priority LOAD | 571 | 601 | 740 | 607 | 884 |
| FIFO, reserve, split | Scratch failure | 587 | 591 | 583 | Scratch failure |
| Wavefront, reserve, synchronous | 485 | 584 | **530** | 592 | 901 |
| Wavefront, when-full, split | **465** | **478** | 578 | **504** | 884 |
| Wavefront, when-full, synchronous | 483 | 483 | 531 | 518 | 903 |
| FIFO, reserve, synchronous | 565 | 595 | 594 | 591 | — |
| FIFO, when-full, split | 572 | Scratch failure | 584 | Scratch failure | — |
| FIFO, when-full, synchronous | 569 | 596 | 599 | 587 | — |
| Wavefront, forces LOAD, vselect, and native VALU | 555 | 524 | 603 | 582 | 1,035 |
| FIFO, forces LOAD, vselect, and native VALU | 619 | 626 | 603 | 584 | 1,101 |

The four best reduced tapes use peak scratch of 922, 1,164, 1,122, and 1,153 words in table order. With an unchanged instruction stream, the original R8 tapes have exact optima of 582 and 608. At R9, the original linear optimum lies between 675 and 676, and the original two-hop optimum is 617. Those results use the fixed no-shift model. The new best R9 tapes reach their own precedence floors of 530 and 504 cycles. [Original-stream study](https://github.com/jmalicki/anthropic-perf-eval/pull/464) They have different physical instructions and scratch bindings.

## Why the R9 linear control left slack

The union of the lifted seven- and eight-word header graphs gives an original critical-path floor of 674. Keeping the chronological sequence separately on every engine and left-shifting to earliest legal cycles reaches 690. This tape preserved the full physical instruction multiset, passed both-header replay and frames, and used no solver. Source-cycle priority in the existing greedy retimer reaches 679, and longest-remaining-path priority reaches 676. Compaction accounts for most of the improvement from 779, even when preserving each engine's order.

The largest native change came from making shifts synchronous under otherwise identical wavefront and reserve settings. The cycle-stripped SSA has identical normalized JSON between arms. Arithmetic work stays at 30,853 lanes. The default arm fragments 100 vectors across two cycles and shifts 332 total. The synchronous arm shifts 430 whole vectors. A fragmented shift reserves the destination at its first lane, holds operands and delays readers until the last lane, and takes next-cycle scalar slots before other ops are considered. A proactive reserve shift can do that even when the current cycle has a free vector slot. These choices change the overlap of address loads and packet work. The median tagged completion cycle across groups moves from 412 to 223 in R3 and from 611 to 256 in R5. Removing the group admission window had no effect. Without justification, the default R9 linear recipe still runs at 779.

| R9 linear physical tape | Cycles | Physical critical path | Critical path with scratch reuse edges removed | Memory edges | LOAD constants | FLOW add_imm | Shifted vectors | Fragmented vectors |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Wavefront, reserve, split | 779 | 674 | 140 | 24,895 | 62 | 15 | 332 | 100 |
| FIFO, reserve, split | 591 | 583 | 116 | 24,895 | 37 | 40 | 355 | 137 |
| Wavefront, reserve, synchronous | 530 | 530 | 173 | 24,895 | 32 | 45 | 430 | 0 |
| Wavefront, forced forms | 603 | 595 | 192 | 24,895 | 74 | 3 | 0 | 0 |
| FIFO, forced forms | 603 | 600 | 116 | 24,895 | 74 | 3 | 0 | 0 |

Recompiling the default forms under FIFO changes 17,605 scratch-address map entries. The five native builds shown here keep the same SSA definition and memory operation family. The forced-form pair preserves the machine opcode counts, but its scratch assignments and physical precedence floors still differ. Removing scratch-reuse edges gives a bound on a relaxed graph. The physical calendar must satisfy those edges. The movement in its bound, the optional encoding choices, and the physical bounds expose distinct effects of recompilation.

Fragmentation count alone gives a poor rule. The R9 linear when-full run fragments 183 vectors and finishes in 578, while the R9 two-hop when-full winner uses 285 fragments. The original full reserve favors the split setting. An experimental ready-queue order based on SSA dependency tails also failed scratch allocation on all four reduced packet plans and took 926 cycles on the full reserve. Pre-allocation critical paths act on a different graph from the successful fixed-tape retimer.

A CP-SAT incumbent can use the faster of complete synchronous and split greedy candidates when both satisfy the solver's exact SSA constraints. Their operation cycles must travel with their distinct shift lane clocks, constant and select encodings, and scratch feasibility. The existing split-hint path can carry fragmented clocks. Choosing one hint leaves both whole and split shift encodings available in the CP-SAT search. The study validates the native candidates independently and leaves solver hint selection to a separate integration.

## Reproduction

The matrix was measured from main at `250b752a` with the two-hop packet changes from #456. The comparison CLI emits physical kernels and compressed SSA evidence, and its fixed-assignment mode only performs graph arithmetic and list scheduling. The native comparisons use no solver budget.

```sh
work=$(mktemp -d)
uv run --locked python scripts/build_slot.py run --slot any-build --who packet-enqueue \
  --purpose 'Compare matched packet enqueue policies' --minutes 8 -- sh -ec '
    ./scripts/build_scheduler_rs.sh --release
    uv run --locked python -m scripts.research.packet_enqueue_control --out "$1/tapes"
    uv run --locked python -m scripts.research.packet_enqueue_control --physical \
        "$1/tapes/r9-linear-wavefront.kernel.json" \
        "$1/tapes/r9-linear-fifo.kernel.json" \
        "$1/tapes/r9-linear-synchronous.kernel.json" \
        "$1/tapes/r9-two-hop-when-full.kernel.json"
  ' _ "$work"
```
