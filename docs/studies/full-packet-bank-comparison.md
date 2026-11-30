# Packet storage and selection in the 880, 934 and 937 captures

The 880 implementation fetches a seven-word depth-5 record for all 32 groups and consumes all 224 useful record words across the three depths. The 934 plan builds three-word depth-5 records for all groups. The 937 plan builds the same seven-word table width as the reference for all parents and uses the grandchildren for four groups. The remaining 28 groups use the child words and fetch their depth-7 nodes separately. Counts come from the issued bundles, checked against the source-directed group annotations. [Pinned reference source](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py#L1140-L1328) · [934 and 937 plans](stage1-bank-pointer.md)

## Physical backing and reads

| Access | 880 reference | 934 | 937 |
|---|---|---|---|
| Depth-3 table on the first visit | Reversed three-word records at physical words 8–31. All groups issue eight vector reads | Three-word records at index offsets 104–127. Groups 0–1 issue eight vector reads each | Three-word records at index offsets 224–247. Groups 0–1 issue eight vector reads each |
| Depth-5 table setup and fetch | Reversed seven-word records at physical words 32–255. All groups issue eight vector reads | Three-word records at index offsets 0–95. All groups issue eight vector reads | Seven-word records at index offsets 0–223. All groups issue eight vector reads |
| Depth-6 child | Groups 5–7 and 16–31 write eight defaults and eight conditional overrides, reload one vector, then XOR. Groups 0–4 and 8–15 issue 16 scalar XORs and one vector select | All groups issue 16 scalar XORs and one vector select | All groups issue 16 scalar XORs and one vector select |
| Depth-7 grandchild | All groups write four scalar word families and reload one vector | All groups issue eight scalar tree reads | Groups 0–3 write four scalar word families and reload one vector. Groups 4–31 issue eight scalar tree reads |
| Depths 8–10 | Every group reads eight vector windows per round and uses word 6 | Depth 8 uses scalar tree reads. Depths 9 and 10 use vector windows for groups 0–15, scalar reads for groups 16–31 | Every group uses carried scalar tree loads at depths 8–10 |
| Depth-3 table after wrap | Groups 0–30 issue eight vector reads at round 14. Group 31 has a separate sibling path | All 32 groups issue eight vector reads at round 14 | All 32 groups issue eight vector reads at round 14 |

The reference writes one additional shallow-table vector into physical words 0–7. Its four depth-7 banks start at index offsets 0, 16, 32 and 48 on the frozen layout, one vector each. It reuses bank `group % 4` and routes rejected writes to physical word 0. Reading and aliasing depend on the original startup having already consumed the header and shallow tree. The reference can leave changes outside the index array under the frozen values assertion. The portable plans preserve that frame on both layouts. Their packet tables and full vector tails stay within the index region, and restored output bank/sink windows come from the values array. The index spans for the full vector reads are 0–100 and 104–132 in the 934 plan, and 0–224 and 224–252 in the 937 plan. In the latter, deep offset 224 is an unused lane. [Reference setup and stores](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py#L1120-L1155) · [Portable table source](../../scheduler_rs/src/kernel_builder/packet_setup.rs)

## Predicates and ordering

The reference read address for the first packet is `8 + 3q3`, where `q3` is the reversed three-bit path. It carries that address into the transition to its next table, `32 + 7q5`, using the next two bits. It uses the low bit of the lazy, XOR-adjusted hash state in the packet and cache path. The bit is one on the left branch, so the reversed record places its left child at word 2 and the right child at word 1. The portable build keeps a mirrored trial index `n = level_last - index` and separately converts it to the depth-5 table address. Both captures issue 32 round-5 traversal FMAs and 32 round-5 table-address FMAs. At depths 8–10 the reference carries a window pointer and its updates in the two later depths use the true hash parity. The 934 plan starts a portable flow-selected window late, in round 9, and the 937 plan carries scalar pointers starting at round 8. [Reference address and bit construction](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py#L1188-L1312)

For every reference lane, its depth-7 bank receives packet word 4 first, word 6 when the first bit is set, word 3 when the second bit is clear, and word 5 when both conditions hold. A false predicate sends its payload to the sink. The four families issue in that order before each lane is observed by the vector reload. The first two families respectively finish before the per-lane second-bit producer in 238 and 134 lanes. No group's default write races with group `g−4`'s previous leaf reload. The smallest measured release-to-next-default gap is five cycles. Where depth 6 also uses the bank, its vector reload precedes the first depth-7 overwrite.

The portable 937 plan uses the same four-step overwrite identity in its natural record order. Its default/first/second/both payload words are 6, 4, 5 and 3. Both predicates are true on left. Its group 0 consumes eight record loads at cycles 67–70, writes to its bank from 68–103 and reloads at 104. In the 880 reference, group 0 fetches at 66–69 and reloads at 100. The 937 schedule already starts writing defaults while packet loads issue. In 934, group 0 consumes eight scalar depth-7 reads at cycles 95–98. Cycle numbers exclude this compiler's initial pause. [Reference bank writes and reload](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py#L1690-L1785)

To capture exact cycles, branch slots and record lane coordinates per group, pass the pinned source, captured reference machine program and both local scheduler/kernel pairs. The extractor checks the emitted instruction counts and cycles against the annotations, and verifies all 256 reference leaf store sequences.

```sh
uv run python -m scripts.packet_bank_rounds \
  --reference-source "$PUBLIC_SOURCE" --reference-kernel "$PUBLIC_KERNEL" \
  --ours 934 "$SSA_934" "$KERNEL_934" --ours 937 "$SSA_937" "$KERNEL_937" \
  --out "$STUDY_DIR/packet-group-trace.json"
```
