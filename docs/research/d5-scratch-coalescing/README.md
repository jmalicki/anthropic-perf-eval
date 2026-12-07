# Scratch coalescing at the D5 packet cut

With the current two R6 half-packet selects, the **one-field lowering still needs eight copies per group**. The result allows arbitrary scratch bases, arbitrary issue order, a common permutation of the packet fields, and exchanges between pointer and child-payload copies. The four-field lowering needs at least **27 of its 32 copies per group**. Its most optimistic saving is 160 arithmetic lanes across 32 groups. Known placements use 32. [Geometry receipt](geometry.json) · [Exact layout solver receipt](layout-receipt.jsonl)

## What the source requires simultaneously

The checked ordinary SSA has eight width-eight D5 packet VLOADs per group. Its paired R6 VSELECTs use the even or odd packet lanes and read both payload fields. The source checker matches the actual physical arms to offsets zero and one of each packet. Each immediate R5 scalar root XOR reads offset two. For group zero the packets issue in pairs at ticks 71, 73, 75 and 77, the shared high predicate is produced at tick 87, and the child selects issue at 90 and 91. The new first pointer consumers use that same predicate. [Source geometry](source-geometry.json)

This ordering follows from dependencies as well as the observed dates. The checker traces the demanded predicate lanes backwards through actual vector and scalar SSA definitions. It finds an unshifted full-width R5 multiply-add on the lineage of every predicate lane, with inputs depending on all eight packet loads. It verifies the relation in all 32 groups. The cut immediately after the last packet load is therefore before either child select and before the first pointer consumer, even if the local issues retime. At that cut there are 16 live child payload versions and eight live pointer versions for the one-field choice. The four-field choice has 48 versions. The allocator may hold live versions in a packet or a copy at the cut. Those counts alone do not require a particular vector base.

## Why placing one field does not make the other words free

Let a width-eight destination view have scratch base A and contain packet lane i at A+i. If its field occurs at packet offset f, direct placement puts that packet's load base at A+i−f. A common permutation gives the same f for all lanes. Placing all eight pointer lanes directly would place the eight packet bases in fifteen scratch words. The two child arms and the pointer vector require 24 live versions at the common cut. Additional copies would be necessary.

For a tighter count, group every child and pointer view by A−f. A packet can align with at most one such group, since its lane i is fixed. Different value versions must occupy distinct live storage. A packet that aligns with k fields has k wanted words in their eventual reader addresses. Two packets in the same group have load bases separated by their lane distance d. The earlier width-eight write can keep at most d of its words outside the later write. When the later writers flank the earlier base, none of its words can survive. The code enumerates view partitions and disjoint sets of packets assigned to them. Each packet keeps its semantic lane. Views from different groups get independent space in this relaxation.

For a one-hop move, an aligned word cannot be recovered by copying it to the same address. It must survive its packet write through the common cut. The one-hop relaxation rejects a same-group pair if both require more than d aligned words alive. To allow arbitrary scalar temporary hops, a second calculation ranges over every load order in a group using subset dynamic programming. Any aligned word clobbered before the cut needs at least two moves, one away from its eventual address and one back. Each unaligned word needs at least one move. The optimistic saved-work count for a set of k aligned words with at least c clobbers is k−2c. The bound charges both child and pointer moves and grants free allocation for temporaries.

| Readout and pointer fields | Total demanded placement words per group | Copy lower bound, one hop | Copy lower bound, arbitrary scalar hops | Verified local upper bound |
| --- | ---: | ---: | ---: | ---: |
| Four-lane geometry control, two halves and one pointer field | 12 | 4 | 4 | 4 |
| Actual eight-lane halves, one pointer field | 24 | 8 | 8 | 8 |
| Actual eight-lane halves, four pointer fields | 48 | 27 | 27 | 32 |
| One full-width VSELECT, one pointer field | 24 | 12 | 12 | — |

The scalar-hop result counts word movements. A copy implemented with one VALU slot for eight words carries the corresponding eight-lane cost. The layout assumptions are a common offset permutation shared by the table records, the original logical lane order, and retained width-eight packet writes and semantic payload readers. This allows either orientation and independent relative scratch translations for the two halves, all offset permutations, and every strict serialization of tied loads. A lane-specific record layout, a different producer or a different payload or pointer consumer can change the bound.

## Exact local layout controls

The CP-SAT model gives each packet and reader view an independent scratch base. It models every packet write, including dead padding. It can place an optional ALU copy after the load and before the consumer, and charges new child copies. Time intervals use two phases per bundle. Reads see pre-bundle versions, and writes occur together after reads. Full-width VSELECT writes are included for undemanded lanes. External predicate and root computation scratch is granted separately. The fixed source-shaped cases use the original load, root and select dates from group zero and insert first pointer reads after its checked high predicate. The free cases retain the producer and reader order and release their dates. The decoded witnesses are checked by a separate interpreter for reaching versions and conflicting writes. These are isolated layout results.

At fixed source-shaped dates with direct child readout the solver proves optima of 8 and 32 copies, in 0.001064 and 0.001552 deterministic units. It finds a four-copy reduced witness in 2.008451 units. All three larger free-layout queries exhaust their two-unit allocations without an assignment. The geometry certificates supply their separate lower bounds. The source-shaped witnesses are legal placements in the corresponding free half-readout cases, so the one-field result closes at eight and the four-field result remains in [27,32].

Merging the half selects could save 32 FLOW issues across the full input. In the one-field configuration it would cost at least 128 additional arithmetic lanes relative to the original eight copies per group. The latest one-field assembly still has 53,417 arithmetic lanes and 925 FLOW issues. The four-field assembly has 54,935 lanes before any coalescing. Even granting the full 160-lane optimistic placement credit leaves 54,775 lanes. The 860 capacity is 51,600 lanes and 860 FLOW issues. These numbers leave room to study a different producer representation rather than a new layout for the same packet contract.

## Reproduce

The source geometry is pinned to the expanded ordinary compiler schedule linked from the expanded-graph studies. The source extractor takes the complete native SSA JSON. The layout run and the version checker need only the archived extracted geometry. Use the project environment with OR-Tools 9.15.6755.

```sh
study=docs/research/d5-scratch-coalescing
python "$study/source.py" native.ssa.json
python "$study/geometry.py"
PYTHONPATH=. python -m scripts.build_slot run --slot S --who d5-coalescing-layout \
  --minutes 4 --purpose 'Price local packet field copies' -- \
  python "$study/layout.py" "$study/source-geometry.json"
python "$study/version_check.py" "$study/layout-receipt.jsonl"
```
