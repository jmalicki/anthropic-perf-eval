# Restoring the raw tree after staging D7 packets

The existing raw setup loads cover much of a protected D7 staging band. They do not capture all 512 words before the proposed writes. Moving the old D3 and D5 tables into the vacated Indices/Values slab removes many late native restores. Most of the raw words those restores hold are also needed for the new D7 restore. On the real #779 calendar, the remaining scratch requirement at the original peak is at least **1,559 words** for Tree+3 staging and **1,567** for Tree+11, against 1,536 physical words.

The audit uses the pinned [ten-group native tape](../dual16-anchor-supply/README.md) and the later [real sparse shared-stage tape](../shared-d7-staging/sparse-splats.md). It evaluates both supported headers. It preserves existing non-table issue dates, forgets destination-alignment constraints when counting live words, grants all missing raw inputs for the scratch-only count, and credits a live original-plus-XOR-mask term as an available raw snapshot. The count applies to a strategy keeping each original word independently available in scratch until its packet's last D7 observer. A new packed encoding, a different calendar, or a spill to memory can change that requirement.

## Capture and interference

| Proposed whole D7 destination | Exact raw words captured by the original stage ticks | Exact captures at any original tick | Optimistic added width-eight snapshots at fixed stage ticks | Complete captured packets without other fixed read/write conflicts |
| --- | ---: | ---: | ---: | ---: |
| Tree+[3,515) | 456 | 508 | 8 | 21 |
| Tree+[11,523) | 440 | 500 | 10 | 20 |

The four Tree+3 words without an exact existing capture are Tree+511 through Tree+514. Tree+11 has the same lower boundary of missing words and extends the missing range through Tree+522. Fixed stage order also misses early words in the middle. Exact capture means a currently issued memory operation supplies the same original word even when protected stores are present. A later raw gather with an input-dependent address does not guarantee a capture of every word.

The staged table's 384 demanded payload words all remain possible until the last D7 gather, original tick 776 on the ten-group calendar and tick 789 on the balanced #779 tape. The full protected footprint also includes the written padding. The fixed-epoch test checks other demanding loads and native memory writes against each packet. No one of the 20 or 21 surviving packets has an existing contiguous eight-word raw restore operand in the tested window. The early backups are usually split between raw loads that differ by four words from the desired restore alignment. Many other packets intersect the D3/D5 tables and R7 anchor bank. The R9 raw-node observers can also read protected tail words while those words would still hold D7 payloads.

## Moving the old table leases

All 24 original D5 table VSTOREs can be translated as one layout into a 393-word span starting at Indices. The writes occupy 192 words. No unrelated demanding source load reads those original writer versions. The translated footprint's initial Values reads end at source tick 21, before its first projected table store at tick 44. Its last D5 reader is at tick 745, before the final Values stores. This checks the memory epochs assuming the original D7 table vacates the slab. It leaves address rematerialization and emitted staging to a full layout implementation.

The complete D3 read/write window is Tree+[255,308). Moving its five source stores and corresponding reads to Indices+[176,229) fits an unused gap in the projected D5 layout. These new D3 addresses stay within disposable Indices, and no unrelated demanded load reaches its five original writer versions.

| #779 original peak at tick 348 | Existing scratch versions released | Raw values still required by new D7 restore | Net scratch credit | Required with stage starting at Tree+3 | Required with stage starting at Tree+11 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Move D5 | 216 | 192 | 24 | 1,564 | 1,572 |
| Move D3 and D5 | 261 | 232 | 29 | 1,559 | 1,567 |
| Also grant relocation of R7 anchor-bank stores | 287 | 256 / 252 | 31 / 35 | 1,557 | 1,561 |

The full D3/D5 move retires 29 whole old restore VSTOREs before charging the new raw restores. The two address placements in the final row retain different sets of original raw words. This row grants a relocated R7 anchor bank while retaining its original logical readers and writers. It does not assign the new bank addresses.

For Tree+3 after moving D3 and D5, the 23 excess snapshot words require at least three eight-word spills at the peak, before pricing address residency. Three spill addresses kept through the peak would raise the covered requirement to 26, so a three-pack plan must rematerialize at least two addresses or reuse live addresses. Each spill needs its own backup VSTORE and reload VLOAD in addition to the actual raw restores. One initial raw snapshot is also still needed under a generous retime. The old calendar has 30 fixed-base VLOADs after the peak. They demand all eight lanes, and none reads Indices/Values. Using the slab for these spills therefore needs a paid reload or a new co-consumer construction.

## One physical lease

A complete executable tape stages one duplicate D7 packet temporarily at Tree+[83,91) and restores those eight original words. The ordinary D7 readers still use the main slab, so the witness isolates the cost of restoring a protected packet. The eight raw words come from two already-issued VLOADs and eight scalar identity copies. The construction adds one FLOW address, one temporary staging VSTORE and one restoring VSTORE. It adds no LOADs.

The serialized witness takes 907 cycles with 10,520 ALU, 5,185 VALU, 1,720 LOAD, 861 FLOW and 623 STORE issues. Physical scratch replay checks 145,242 reaching operand words. Exact symbolic execution agrees on every potentially written final word, including the temporary packet's newly written footprint. Static protected-frame and eight reference replays pass on both headers.

## Shift by one more packet

With the demanded D7 words in lanes 1–3, staging from Tree−5 keeps every VLOAD in bounds. D5 anchors are `Tree−1+8k`, and 63 of them match the existing raw cursor class. The last staged word is Tree+506, below the R9 tail. On the original native address representation, the new D7 pointer is the old pointer minus 2,048 on both ABIs. The late R9 bias can absorb that single layout-wide correction.

The original tape supplies all 512 exact words at some point, including the five leased header words in the initial VLOAD at absolute zero. Of those, 460 are available by the current stage writes. The 52 remaining captures cover Tree+203 through Tree+254. The fixed-date STORE matching places at most 57 packets before the first D7 gather. It reaches the same 57 even when a stage can advance to its original payload-ready tick and all original STORE holes and unlimited scratch lifetimes are granted. The missing seven need a changed capture or staging calendar rather than an additional source of raw tree data. The scratch-only optimistic requirement after D3/D5 release is 1,556 words at the original #779 peak, before holding additional unmodified header words for a full-width restore.

The first packet has a separate full physical lease control. It writes the header and first raw tree words after setup. The one subsequent scalar LOAD of header field 4 becomes a read of the original cached header word. Two final VSTOREs restore the full header and early tree packs from the existing raw loads. Reallocating the two original VLOAD results avoids new scalar copies. The full symbolic check covers two existing VSTORE operands that retain their original scratch coordinates where they mix the old header result with other values. This control leaves the actual D7 gathers in the original slab. It runs in 906 serialized cycles with 1,719 LOADs, one fewer than the source, one additional FLOW, three additional STOREs and 145,234 checked scratch reads. Both ABIs pass exact symbolic final-memory, static frame and full reference replays.

## Three-pack spill invoice

For the Tree+3 analysis, the raw packets beginning at Tree+79, +87 and +95 can use Indices+80, +88 and +96, respectively. These raw values are all absent from still-live native scratch at the projected peak. The three physical eight-word spills give an optimistic scratch count of 1,535 at that peak after D3/D5 relocation. The early bank addresses can be formed with ordinary ALU XORs from already resident operands at ticks 35, 36 and 39. Three earlier STORE holes and late LOAD/STORE holes exist. The late bank addresses and tree restore addresses can use six FLOW immediates, with no address held across the peak. The projected resource invoice includes these six address operations, three spill STOREs, three reload LOADs, the separate new narrow-tail capture for Tree+3, and the actual tree restore stores. This is a local port-and-occupancy check; it leaves the full layout's raw conflicts and allocator resolution open.

The Tree−5 layout presents an issue-budget route for those same six late FLOWs. Its R9 bias leaves are 509–512 on both ABIs. Four ALUs can generate them in the four original #779 rebase bundles using proven resident values 256, 1 and 2. Together with re-encoding the three existing stage-address FLOW operations as scalar ALU issues, that can fund the six spill and restore immediates. Replacing the three stage-address LOAD literals and the single header LOAD while adding three spill reloads gives a projected 1,719 LOADs. This arithmetic is conditional on the complete staging, address and scratch changes being scheduled together.

## Reproduce

Run from the root of this checkout. Give the audit a new output directory.

```sh
study=docs/research/tree-d7-lease
audit=$(mktemp -d)/audit
PYTHONPATH=. python "$study/geometry.py" --out-dir "$audit"
PYTHONPATH=. python "$study/exchange.py"
PYTHONPATH=. python "$study/release.py" "$audit"
PYTHONPATH=. python "$study/lease.py" "$audit"
PYTHONPATH=. python "$study/header_lease.py"
PYTHONPATH=. python "$study/stage_order.py" "$audit"
PYTHONPATH=. python "$study/spill.py" "$audit"
PYTHONPATH=. python "$study/bias.py"
```
