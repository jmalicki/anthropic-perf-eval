# Overlapping shallow packet windows

The public 880-cycle kernel uses the overlap consumer at all 32 round 4 groups and at 24 round 15 groups. It issues two vselects per group. For parity `p`, the condition starts at the group's branch vector plus `p` and the source arms start at the parity packet window plus one and plus zero. The XOR for logical lane `i` reads the selected output at parity `i % 2` and offset `2 * (i // 2)`. Of the 448 nominal outputs, 446 follow this pattern. Round 15 group 30 uses a different scalar path for lanes 5 and 7. [Pinned public source](https://github.com/Sakauma/my_original_performance_takehome/tree/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d)

For example, round 4 group 0 loads its even packets into scratch bases 742, 744, 746 and 748 and the odd packets into 714, 716, 718 and 720. Each stream starts its four loads at cycles 37–40 and consumes each root at the next cycle. The root is word 2. The next load overwrites that word when the root XOR reads the old value in the same bundle. The children remain at words 0 and 1 of each load. The two selects issue at cycles 51 and 52, reading those pairs with shifted vector operands. The semantics come from the machine committing writes at the end of the bundle.

The packet emitter in #129 puts each root at word 0 and its children at words 1 and 2. With two-word spacing, the next load would overwrite the preceding packet's second child. Reversing the load order would let earlier loads overwrite later children. The producer can instead lay out the same three-word record as child, child, root. This preserves stride, load address range and the memory footprint of the shallow table. The consumer must establish that no discarded suffix word or odd select output is observed.

## Simulator replay

The replay uses random packet tables, lane addresses and values. It checks the complete output memory image in both local and frozen machines for 128 seeds per case. It also verifies that using the original word order or delaying the first root across its overwrite gives a different output.

| Fragment per group | Loads | Scalar ALU, including root XORs | Flow selects | Packet scratch span |
| --- | ---: | ---: | ---: | ---: |
| Two XOR packs and one select | 8 | 24 | 1 | 64 words |
| Two overlapping parity streams | 8 | 16 | 2 | 28 words |

A parity stream places four eight-word loads at offsets 0, 2, 4 and 6 in a 14-word span. The replay writes the select output back over that stream after the final load. Scratch spans in the table count packet input buffers and exclude the arithmetic outputs and state. The replay counted equal active cycles when the branch bit and child value were ready together. When the bit was ready three bundles earlier, it counted 8 active cycles and 9 bundles for overlap versus 9 active cycles and 11 bundles for pack-XOR. These are standalone fragment measurements at synthetic readiness times.

## Whole-kernel boundary

The pinned #129 stage 1 plan reproduced 934 cycles with the strict frozen harness, 932 scheduled cycles before the two pauses, and peak live scratch of 1,522 words. The SSA includes 2 shallow pack-XOR sites in round 4, 32 in round 15 and 32 deep sites in round 6. The published overlap pattern applies to two-level packets. Live grandchildren in the deep fragment require a different treatment.

For each of the 34 shallow sites, the audit follows both XOR arms back to words 1 and 2 of the same load and its parent XOR to word 0. All 34 sites already issue loads in parity order. No site reads all six vulnerable roots before their respective overwrite. All 34 could satisfy the dependency timing if ALU slots were unlimited. None could move the six early roots into existing ALU slots while fixing every other operation's issue cycle, even when the test releases all eight old root slots and ignores placement conflicts and the new child work. This rules out that fixed-schedule splice. The schedule reaches physical address 1,521, leaving 14 scratch words above its highest address, compared with 28 for the two parity windows.

A whole-kernel implementation needs a shared offset-aware scratch placement with full eight-word write intervals, a positive separation between overlapping loads, and a zero-latency root-read-before-overwrite edge. It also needs to model the shifted condition read and the select's dead odd lanes. Treating all packet loads as ordinary independent vector values cannot express the placement. The measured replay leaves whole-kernel scheduling and allocation open.

## Reproduction

Export a scheduler JSON from [the pinned plan](stage1-pointer-934-plan.json) with `build_kernel_with_args(**plan["build_options"], emission_plan=path, output_json=...)`, then run the replay with that scheduler JSON.

```sh
uv run python -m scripts.replay_packet_overlap --schedule "$SCHEDULE_JSON"
```
