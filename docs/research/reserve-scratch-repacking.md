# Guarded scratch repacking for the 883-cycle reserve tape

The [native 883 tape](https://github.com/jmalicki/anthropic-perf-eval/pull/406) has 703 FLOW instructions with at least 180 subsequent dependency cycles on its original physical scratch assignment. At one FLOW slot per cycle, this gives a matching fixed-graph lower bound of 883. Scratch recoloring changes the reuse edges while preserving every reaching word and issue position from the source tape.

With a four-cycle reuse guard, ordinary first fit stalls on an eight-word component originally at word 25. At that point, 337 candidate positions conflict with exactly one placed component. The optional `--repack-one` repair tries those single-blocker positions in normal first-fit order. It temporarily moves the blocker out, checks the incoming component, and finds a new placement for the blocker against the entire remaining occupancy. Both placements use the same guarded spans as ordinary first fit. A failed attempt restores both the guarded occupancy and the prior placement. The search is exhaustive for a single relocation at each stalled step. The allocator may still fail if an insertion needs several components moved together or a different earlier placement.

| Scratch placement | Critical path | FLOW with at least 180 later cycles | Fixed-engine window floor | Window floor with synchronous shifts |
|---|---:|---:|---:|---:|
| Original | 882 | 703 | 883 | 883 |
| Gap 1, first fit | 699 | 668 | 881 | 879 |
| Gap 2, first fit | 637 | 659 | 880 | 879 |
| Gap 3, first fit | 602 | 646 | 880 | 879 |
| Gap 4, single-blocker repair | 581 | 643 | 880 | 879 |

The bounds include physical scratch reuse and the union of symbolic memory dependencies for both header layouts. The gap-four tape retains all 883 issue positions. Its lower bounds leave 882 open to retiming. The RAW and memory-order relaxation still has a critical path of 291.

The gap-four repair fits all 9,897 components, relocates 8,794 from their original word, and passes all 146,316 reaching-word comparisons. An independent interval replay checked 65,958 adjacent cross-component occupancies for the four-cycle separation. Its instruction-list SHA-256 is `8c45811c271f9021a41c500a5810066020b5bb6ed5255b86a26d85ba14627db4`. It passes strict frozen grading and replays at 883 on both header layouts for seeds 123 and 9241, with exactly 256 index words and 256 value words written in each run.

Run from a project environment using the native source tape with instruction-list SHA-256 `4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b`.

```sh
uv run python scripts/build_slot.py run --slot any-build --who reserve-repack \
    --purpose 'repack the 883 physical scratch assignment' --minutes 2 -- \
    uv run python -m scripts.research.retiming_scratch /path/to/native-883.kernel.json \
    --reuse-gap 4 --repack-one --window 0 180 --out /path/to/repack-4.kernel.json
```

Lift the emitted tape with `scripts.research.core_guided_retiming.lift_tape` using `MemLayout(10, 256, 16)` and `ExtendedHeader(10, 256, 16)`. Use `scripts.kernel_lift.asap` and `heights` on the condensed graph, then call `scripts.reschedule_kernel.capacity_window_floor` with the empty shifted set or the VALU operations outside `NON_SHIFTABLE`.
