# Native packet pointers and value records

The public 861 uses four fields of a depth-5 record as addresses of depth-7/8 records. On frozen seed 1 all 256 items routed one such pointer through a memory bank before loading both node values. The native 895 uses these fields for four depth-7 values and gets the depth-8 node from the original tree. The semantic comparison follows every node operand back to its packet field. [Executed operand trace](packet-fma-recurrence.md)

## Computing the next address

The native compiler can stage three ordinary records in the consumed index and value arrays. Depth 5 occupies 96 words, depth 7 occupies 384, and depth 3 occupies 24. All eight-word read windows fit within the 512 words available across both arrays. The depth-7 load supplies both its parent and the two possible depth-8 children. After that packet, the next address lies in the original tree.

For an ordinary depth-5 rank k and right-edge bits h,l, the depth-5 address is I+3k and the depth-7 address is I+96+3(4k+2h+l). Reusing the preceding address therefore requires a header-dependent correction. For the next raw-tree access the scale is 4 times the modular inverse of 3. The emitter uses the vector read start, including any lookbehind displacement, in its correction.

| Height 10, batch 256, 16 rounds | Cycles | Peak scratch | ALU | VALU | LOAD | STORE | FLOW |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Incumbent | 895 | 1533 | 10614 | 5332 | 1684 | 1087 | 846 |
| Independent index lookup on the three tables | 934 | 1151 | 11002 | 5560 | 1706 | 95 | 492 |
| Carried physical address | 923 | 1241 | 10826 | 5493 | 1712 | 95 | 588 |
| Carried address with the incumbent round-3 forms rebound | 932 | 1292 | 10972 | 5544 | 1713 | 95 | 623 |

Carrying the address removes 712 arithmetic lanes on the same three-table layout and consumes 96 more FLOW slots. The 923 tape still needs 1,500 more arithmetic lanes than 895. It issues 63 setup VSTOREs and 32 final VSTOREs. The last input read is at cycle 41. Depth-7 reads end at 809 before the first final value write at 810. Depth-3 reads continue through 899. The lease checker compares each full record read footprint with the restores that overlap it. The strictly graded 923 tape passes all eight frozen correctness cases and all speed thresholds. Symbolic physical replay proves agreement with its emitted SSA for both supported benchmark headers and zero initial indices.

## Storing the next address

An optional native anchor with `per_descendant: true` stores the four target addresses in ordinary left-to-right order. The target uses `lookup: anchor`. Two per-lane path bits select the pointer. A single-anchor source continues to use the rightmost descendant address plus a signed digit adjustment. Pointers are built from the actual input header. Each target VLOAD supplies the following two rounds, and the next raw-tree gather can consume that physical address. A bank route shares the four pointer fields across the same packet loads, steers their scalar stores to a bank and sink, and reloads the selected vector. The checker first derives the lookup footprint from its equal mirrored coordinate. An explicitly emitted vector identity carries the chosen address into the final graph.

Keeping all three tables resident costs 504 payload words with implicit addresses, 536 with one pointer per depth-5 row, and 632 with four. The latter needs another 120 words under this declared format. With the same depth-3 table and complete depth-7 triples, at most eight of the 32 rows can additionally carry one pointer, or two rows can carry all four. A per-group choice must handle every possible input row. Removing the depth-3 table permits a complete single-anchor trial on the benchmark. Packed, anchor-written-but-unused and anchor-consumed all take 1051 at 1040 FLOW slots. Consuming the stored field adds 504 arithmetic lanes compared with writing it and retaining mirrored lookup. All three pass complete observable-frame replay on both headers.

The following two independent shapes fit four pointers per row without borrowing any protected tree memory. Both continue from their target packet to a raw-tree gather. The differing batch and round counts make the two timing columns separate workloads.

| Source and consumer | Depth 3→5→raw 7, batch 256, 16 rounds | Depth 5→7→raw 9, batch 320, 11 rounds |
| --- | ---: | ---: |
| Packed independent coordinates | 965 | 949 |
| Single target anchor | 968 | 950 |
| Four pointers, direct select tree | 979 | 959 |
| Four pointers, bank first legal site | 980 | 967 |
| Four pointers, bank all legal sites | 1366 | Scratch assignment needs 3562 words |

The first workload banks 32 sites, issuing 1075 STORE and 1947 LOAD slots. It passes the eight frozen correctness cases and seven of eight speed thresholds. A separate checker proves that its tape implements its emitted SSA on both benchmark headers. The corresponding cross-program symbolic test returns UNKNOWN for loaded-pointer bounds. Reference replay includes deterministic inputs covering every target rank for both workloads and both headers. Frozen 895 remains the incumbent.

The typed CP-SAT model prices complete emitted alternatives. It charges the common setup stores once per physical layout and retains every other measured instruction in the selected recipe. Among these emissions it favors packed coordinates at pooled count floors of 943 and 892, respectively. These are count floors for the selected programs. Changing the tree lease, layout, instruction schedule or route may change them.

## Reproduction

Build the checkout's native extension, then run these commands in its Python environment.

```sh
python -m scripts.research.short_packet_chain "$OUT/short"
python -m scripts.research.pointer_packet_routes "$OUT/fitting" --depth 3
python -m scripts.research.pointer_packet_routes "$OUT/deep" --depth 5 --batch 320 --rounds 11
python -m pytest -q tests/test_four_pointer_packets.py tests/test_packet_records.py
sh scripts/check_upstream.sh --strict --kernel "$OUT/short/carry-initial.kernel.json"
python -m verification.kernel_dataflow --kernel "$OUT/fitting/bank.kernel.json" --scheduler "$OUT/fitting/bank.ssa.json"
```
