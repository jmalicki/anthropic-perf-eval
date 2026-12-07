# A shared terminal parent and child readout

One width-eight LOAD can supply the chosen R9 parent and either R10 child before the terminal hash bit exists. The six-word layout below achieves that for all 1,024 paths on both native Machines. On the five-field dual16 calendar, an eager in-place implementation still needs **at least 1,760 whole-program LOADs**, even with free address arithmetic and free field transposition. The budget at 860 cycles is 1,720. The calculation includes materialization and restoration of the protected Tree.

## Six words cover two neighboring parents

Number the 512 R9 parents from zero and let a pair contain parents 2i and 2i+1. Store the four leaves of those parents in ascending heap order, followed by the two parents. The 256 six-word records occupy exactly the original 1,536 Tree words starting at offset 511. Every word changes home. A width-eight read of the last record reads two harmless padding words in the input slab.

For an R9 ordinal j, the window starts at Tree + 511 + 6⌊j/2⌋. With low ordinal bit l and terminal ordinal bit b, the parent occupies physical port 4+l and its child occupies port 2l+b. These are ordinary heap ordinal bits. A mirrored native predicate reverses the corresponding select alternatives.

The dual16 D7 pointer is P7 = Slab + 4g − 4, where g is the D7 ordinal. With high ordinal bit h the R9 window address is 3P7 + (Tree + 523 − 3Slab + 6h). A high-bit bias select and one FMA suffice. The two later predicates select already-loaded data. Exhaustive native tests use distinct values for all Tree nodes, check every parent and both descendants, and verify complete memory after the inverse permutation. The setup control uses an in-place permutation of 768 contiguous two-word units with two eight-word scratch buffers. It costs 770 LOADs, 1,536 STOREs and 1,546 FLOW issues in each direction. These are measured construction costs, separate from the more generous lower bounds below. [Machine results](machine.json)

## Whole-program resource budget

The controls use the 1,169-bundle compact dual16 tape. Its 1,715 LOADs include 256 R9 gathers and 256 R10 gathers. Each of the latter reads a lane of one of exactly 32 terminal vector FMAs. Every other original read can touch at most four words of the proposed region, at offsets 2043 through 2046. No original STORE touches it. The two abstract header runs agree. [Source audit](audit.json) · [Five-field control](../scatter-packet-consumers/five-fields.md)

| Resource | Dual16 | Six-word direct readout |
|---|---:|---:|
| ALU + 8 VALU | 52,120 | 51,864 before setup and field packing |
| FLOW | 860 | 892 before setup and field packing for the literal vector-select implementation |
| LOAD | 1,715 | ≥1,760 for the scoped eager implementation |
| STORE | 541 | ≥925 for the scoped eager implementation |

The arithmetic estimate removes one terminal FMA per group. The new pointer FMA replaces the R9 add. For FLOW, dual16 has three R9 coordinate selects and one terminal bias select per group. A direct vector implementation has one pointer-bias select, one parent select and three selects for the late child. This comparison grants already-packed input and result vectors, and free shared constants. The concrete cycle mover would require 2,999 whole-program LOADs and 3,613 STOREs even under those grants.

The LOAD lower bound assumes the entire table is ready before the first R9 gather, and the full table stays staged through the last R9 gather. The permutation moves unencoded source words. Original unaffected consumers keep their relative boundary and their separately live scratch values. This gives a specific test for another placement or scheduling strategy.

- The original layout needs 1,536 independent words at new positions. Even crediting all four possible source words from other reads leaves at least 192 setup LOADs.
- Immediately before the first R9 gather at dual16 tick 224, **883** distinct scratch words have future readers among original STOREs, other LOADs, XORs, shifts and nonterminal FMAs. This count omits every terminal FMA and all unused initial words. At most 653 scratch words are available for additional raw backups across this cut.
- Consider legal inputs with identical starting values and zero indices for all items. They follow the same path. All 256 fused gathers together return at most eight distinct staged words. Grant all eight to restoration, even padding lanes, and grant the four other potentially exposed words again. Distinct Tree word identities outside this path still require preservation. Restoration needs at least ⌈(1,536 − 653 − 8 − 4)/8⌉ = 109 LOADs.
- Keeping all unrelated accesses gives 1,715 − 512 + 256 + 192 + 109 = **1,760**. In this model, reaching the 860-cycle LOAD budget requires at least 972 backup words across the first R9 gather, leaving at most 564 for ordinary scratch. A revised calendar must free at least 319 of the 883 counted words at that boundary. These conditions leave partial materialization, data-dependent staging and different upstream operand representations open.

## A lower bound for other single-copy layouts

Even with arbitrary per-parent starts and field ports, an injective one-copy rearrangement must move at least **678 original words** to fuse every parent with both children. If m of the 1,024 leaves move, at least g = 512 − ⌊m/2⌋ parents have an unmoved child. Each of those parents must move, since the original distance to its own child is at least 512. Its new home must lie within seven words of the original leaf interval. There are at most m vacated leaf positions and 14 additional positions in that expanded interval. Thus g ≤ m+14 and at least m+g words move. Minimizing this expression over integer m gives 678. This lower bound permits both ends of the leaf interval to grow and makes no claim of attainment.

## Why intact eight-word block transfers are insufficient

The original upper Tree has 64 pure parent blocks and 128 pure child blocks of eight words each. Suppose each block is kept intact in one disjoint copy, in any order, with any per-parent VLOAD start. A child block with zero adjacent parent blocks leaves eight child words beyond reach of any parent in one width-eight read. With one adjacent parent block, the farthest child word is still at least eight positions from the nearest parent. With two, grant full coverage. The 64 parent blocks supply at most 128 adjacent sides, so the minimum number of unreachable child words is **128**. At least 64 distinct parents require an exception even granting both missing children per affected parent.

The bound on child words is attained. For eight consecutive parents, place their first eight leaf words, then all eight parents, then the last eight leaves. Exactly one child of the first and last parent lies outside their respective reachable windows. Across the full Tree this leaves 128 child words among 128 parents. A design using whole-block moves must pay for fragmented or duplicated fields, or provide a second readout on the affected paths.

The earlier D7 two-hop family packs 504 raw words into the disposable input slab. The terminal sibling region instead contains 1,536 independent protected words and requires restoration. The earlier single-parent interleave and the R13–15 ancestor record solve different field and lifetime constraints. [D7 two-hop packets](../terminal-two-hop-packets.md) · [Three-word descendant](../three-word-descendant/README.md) · [Terminal ancestor record](../terminal-ancestor-record/README.md)

## Reproduction

Run from the repository root with the pinned dual16 native kernel and SSA directory. The source audit can alternatively take the digest-checked compact tape via `--tape`. The Machine experiment supplies its own distinct Tree payloads and needs no external artifact or solver.

```sh
export PYTHONPATH=.:docs/research/scatter-packet-consumers:docs/research/native-lease:docs/research/ssa-gather-fields:docs/research/d7-edge-readout:scripts/research
python docs/research/terminal-sibling-transfer/terminal_transfer.py --archive "$ARCHIVE"
python docs/research/terminal-sibling-transfer/packet_machine.py
```
