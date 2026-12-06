# Rebinding scratch on the interleaved packet tape

A one-cycle reuse guard between scratch components gives a **932-cycle** schedule for the
[interleaved R3/R5/R9 program](../interleaved-fixed-retiming/README.md).
The same retimer gives 965 on the original binding. The verified lower bound
drops from 901 to 880 under the new binding.

| Scratch binding | Critical path | Two-sided bound | Height-priority replay |
| --- | ---: | ---: | ---: |
| Original | 884 | 901 | 965 |
| Two implicated ADD_IMM result components | 884 | 901 | 964 |
| One-cycle guard between components | 731 | 880 | 932 |

The allocator translates groups of reaching word versions whose relative
offsets are determined by contiguous physical operands. It preserves
pre-bundle reads and post-bundle writes. The guarded first-fit allocator
relocated 8,317 of 9,746 components within 1,536 words with single-blocker
repair enabled. The guard applies between independently placed components.
The reaching-word checker verified 144,952 read lanes at the
source clocks. The 21 initially read words have initial value zero under both
machines. Independent lifting finds identical memory footprints on both
bindings and both ABIs. The memory graph retains all 42,441 edges and its
audit checks 83,800 overlapping pairs per ABI.

The 901 bound on the original binding follows from 26 startup LOAD issues
confined to ticks 0–11 after propagating saturated FLOW windows at H900.
In the original scratch binding a constant at source tick 0 and a header
index at tick 2 both write word 1535. In the guarded binding the header index
writes word 0. A vector shift at source tick 28 and an address ADD_IMM at tick
30 originally both wrote word 369. In the guarded binding they write
427–434 and 211 respectively. Both reuse edges disappear. The retimer rebuilds
scratch precedence on the actual new operands, including any new reuse edges.

A local control relocates only the ADD_IMM destinations written at ticks 4
and 30, from words 0 and 369 to words 83 and 618. Both translations fit the
source-clock liveness. The resulting 964-cycle tape passes all four replays.
Other scratch dependencies still induce a startup overload at H900: the new
certificate confines 19 LOAD issues to ticks 0–8, with 18 slots.

In the guarded binding, H879 confines 9,649 ALU instructions to ticks
68–871, with 9,648 slots. This proves 880 for the new fixed graph and leaves a
52-tick gap to the replayed upper bound. The operation counts are unchanged,
including the 640 pooled arithmetic lanes over H860 capacity. Trying a
four-cycle guard with the same allocator stalled at a component originally
starting at word 825. The search did not establish that a four-cycle guarded
layout is impossible.

## Reproduction

Use the [source tape from #691](../interleaved-fixed-retiming/tape.json.gz) and
the same native archive as [#680](../scatter-alias-retiming/README.md).
Set `ALIAS_CHECKOUT` to [#684 at revision 6e3c32eb](https://github.com/jmalicki/anthropic-perf-eval/tree/6e3c32eb62e0bec1e9844421458bdad205d4aceb)
and `ORIGINAL_883` to the archived `native.kernel.json`. The driver
independently lifts both bindings, verifies both bounds, and checks full
replay against the reference and protected memory at seeds 123 and 9241 on
both machines. It uses no CP solver. Use a fresh output directory.

```sh
export PYTHONPATH=".:docs/research/scatter-alias-retiming:${ALIAS_CHECKOUT:?}/docs/research/ssa-gather-fields"
python docs/research/interleaved-scratch-rebinding/rebind.py \
  docs/research/interleaved-fixed-retiming/tape.json.gz "$ORIGINAL_883" "$OUT"
```

Pass `--local-control` and a different output directory to replay the two
local moves. The guarded source has canonical digest
`2cdae658c5d4a0de5ccb22410a31452ac3b722c39480c6bbab7654c405473d69`.
The [932-cycle tape](schedule.json.gz) has canonical digest
`a2c3a80bbf28b93acea05e8615b0b8cfd3697804bce5fb2e9f9e3c883fd87107`.
The [guarded receipt](receipt.json.gz) records both bounds and sets of replay
cases.
