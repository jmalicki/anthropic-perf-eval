# Reading three terminal tree levels from one packet

The native compiler can move all 256 packet loads from R14 to R13 and use each eight-word load to supply the current node, both possible R14 nodes and all four possible R15 nodes. The full kernel runs in **915 cycles** with the ordinary pointer calculation and **906** when four precomputed pointers replace two stages of index arithmetic. The original graded reference runs in 883. The principal cost is arranging six words from each loaded packet into the lane order of three vector selects.

The prototype and replay driver are in [compiler.patch](compiler.patch). The [machine receipts](receipts.json) include exact tape digests, scratch peaks and all five issue counts for 17 full kernels. These experiments use the complete 2,047-node tree, 256 inputs, 16 rounds and the frame-preserving memory contract.

## Two views of the same records

Each D3 record has four words. Two sibling records together contain one D2 root, two D3 nodes and four D4 nodes. The D2 root also occupies the spare word in the second record. Early R3 loads read the original D3 root and children. Late R13 loads read a whole sibling pair. The source saves an input group’s packet through R15 and the other groups can retain the original shallow route. Both views use the same initialized memory.

The first geometry stores 384 D7 words, 96 D5 words and 32 shallow words in that order. On the early R3 visit the width-eight window starts four words before a four-word record. The second geometry puts shallow words first, then D5 and D7. Its D7 windows start five words before the three-word record. Both arrangements stay within the 512 available index and value words, including the last vector read. The early R3-to-R5 pointer carry remains available with a stride of four. The native carry requires a multiplier solving `4M = 4 × 3 mod 2^32`, which admits `M = 3`.

| Geometry and full-kernel choice | Cycles | Arithmetic lanes | LOAD | FLOW | STORE | Peak scratch |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Original 883 pin | 883 | 52,655 | 1,655 | 861 | 95 | 1,224 |
| Shallow table last, original visits | 893 | 53,211 | 1,675 | 765 | 96 | 1,254 |
| Shallow table last, fused visit | 915 | 54,499 | 1,676 | 733 | 96 | 1,288 |
| Shallow table last, fused visit and four pointers | 906 | 54,011 | 1,679 | 829 | 96 | 1,333 |
| Shallow table first, original visits | 885 | 52,700 | 1,659 | 861 | 96 | 1,332 |
| Shallow table first, fused visit and four pointers | 906 | 54,012 | 1,663 | 829 | 96 | 1,360 |

On the reference tape, R13 selects the D2 node using three vector FLOW instructions per group. R14 uses three more FLOW instructions on the same two early predicates to compute a coarse D3 address, then applies a vector FMA on the third predicate. Starting the fused record at R13 removes those two original selection trees. Selecting its four possible base addresses with the first two path predicates removes all 32 R12 path FMAs and all 32 R13 address FMAs. Shared setup leaves a net saving of 488 arithmetic lanes in the shallow-last layout.

## Six field transposes

Each R13 load supplies six future words. In the ordinary fused graph the compiler copies those words into six contiguous vector groups. The 1,536 scalar identity copies have no direct scalar readers. Every assembled vector feeds exactly one R14 select, and each of the three R14 selects consumes two fields. A fixed-clock scalar-select lowering can remove some of these copies after scratch recoloring. [Placed scalar select study](https://github.com/jmalicki/anthropic-perf-eval/pull/434)

The STORE alternatives use original shallow tree words as temporary eight-word banks. They save the entry words, store a field from each lane, reload the contiguous vector and restore the original tree words. The memory contract checks the scalar restore against the matching original scalar load. Store order and anti-dependencies are present in each emitted graph.

| Shallow table first | Cycles | Arithmetic lanes | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: |
| Four fused groups, ordinary copies | 888 | 52,892 | 1,663 | 857 | 96 |
| Four groups, one banked field | 888 | 52,860 | 1,678 | 860 | 136 |
| Four groups, two banked fields in two buffers | 892 | 52,828 | 1,694 | 864 | 176 |
| Four groups, six banked fields in six buffers | 970 | 52,700 | 1,742 | 895 | 336 |
| Four groups, six fields sharing one buffer | 894 | 52,700 | 1,698 | 860 | 296 |
| Eight groups, six fields sharing one buffer | 922 | 52,668 | 1,724 | 854 | 488 |
| Ten groups, six fields sharing one buffer | 1,172 | 52,652 | 1,734 | 854 | 584 |

For the measured shallow-first cohorts, the ordinary route pays 32 shared setup lanes and 40 arithmetic lanes per fused group over the 52,700-lane geometry control. Erasing all 48 copies per group gives the optimistic expression `52,732 − 8 × groups`. At 32 groups this leaves 52,476 lanes, 816 above the entire pooled arithmetic capacity of 861 cycles. This projection assumes free routing and unchanged remaining work. With one, two, three or six separate field banks used by every group on the shallow-last graph, the measured native greedy allocation requested 2,743, 1,794, 2,344 or 3,696 scratch words. Those four graphs have no score from that allocator.

## Replay and verification

Use this directory’s patch against `65bef246be71f76af8b357e562151713c759e4b7` in an isolated checkout, then build the release extension with the repository’s usual build-slot workflow. The patch adds the generator and its native lowering to that checkout. Its experimental bank choices were checked with the saved 883 recipe.

```sh
git apply --check /path/to/terminal-ancestor-record/compiler.patch
git apply /path/to/terminal-ancestor-record/compiler.patch
python -m scripts.research.ancestor_packet /tmp/ancestor-915 --mode fused
python -m scripts.research.ancestor_packet /tmp/ancestor-906 --mode select
python -m scripts.research.ancestor_packet /tmp/ancestor-885 --mode matched --front
python -m scripts.research.ancestor_packet /tmp/ancestor-bank --mode select --front --groups 4 --bank-fields 1
python -m scripts.research.ancestor_packet /tmp/ancestor-shared --mode select --front --groups 4 --bank-fields 6 --bank-capacity 1
sh scripts/check_upstream.sh --strict --kernel /tmp/ancestor-906/ancestor.kernel.json
```

Every scored row passed both native simulator layouts and the machine dataflow check. The 915, shallow-last 906, shallow-first 885 and four-group single-field 888 tapes also passed the strict frozen suite. On each of those four tapes an additional 20 comparisons against the exact 883 control used ten seeds on both layouts, checked the whole header and tree against entry, and compared the complete values and tail. The standalone generator reproduced the 915 and shallow-last 906 tape digests byte for byte.
