# Loaded pointer fields and ordered bank overwrites

In two frozen-layout executions of the pinned public 861 reference, 263 vector loads take their address from a prior load. Seven use entry header words. The other 256 are exactly the round-7 node gathers. The matched 887-cycle dual16 and 883-cycle ordinary compiler tapes each have two load-fed vector addresses, both from header words. The checker follows the committed scratch and memory version for each operand and checks all 256 final Values on seeds 123 and 9241.

| Round-7 address path | Reference | Dual16 | Ordinary |
|---|---:|---:|---:|
| Final node gathers | 256 | 256 | 256 |
| Last address producer | Bank VLOAD lane | FMA lane | FMA lane |
| Round-7 FMA lanes in the gather address cone | 0 | 384 | 512 |
| Round-7 pointer-bank reloads | 32 | 0 | 0 |

These are physical counts on executed paths. Reattaching the mandatory normalized terms from the [packet recoding study](../packet-recoding-proof/README.md) to their issuing slots explains the full 423-FMA difference between dual16 and the reference. Dual16 has 384 more round-7 address terms, 32 more round-14 address terms and eight more round-0 hash terms. The reference has one more setup FMA. All other round/role counts agree on the two seeds. That leaves 39 of the 423 terms outside round 7.

## The reaching value

Each of 32 setup VSTOREs contributes one eight-word record for an actual depth-5 node. Thirteen records use Indices and 19 use Values. The first seven words contain masked left child, right child and root followed by four descendant pointers. The pointer field order is 01, 11, 00, 10. The checker follows the first three words to their original tree values and verifies the value of all 128 constructed pointer words. For left-to-right heap numbering and depth-7 node index `j`, the frozen-layout pointer value is `514 - 4*(j-127)`. Lane 2 of the resulting VLOAD supplies the masked depth-7 node. The observed root words reach from 63 setup VSTOREs in protected Tree. The pointer generation cone visits 120 ALU, seven VALU and seven FLOW issues, including shared setup. These counts stop at prior loads, literals and semantic hash, node or parity anchors. They measure dependence and can overlap other named cones.

All 128 far pointer words are physically read, and 108 provide at least one selected pointer per seed. Their latest physical reads finish at tick 628. The first later overwrite is at 751 and 52 versions remain in disposable Indices. The near bank reuses two contiguous eight-word windows at Indices-relative offsets 11 and 27. Every reload lane produces one reaching gather address. A reaching near-bank pointer lives up to 36 ticks. All 256 are overwritten, including 196 whose final read and next overwrite coissue against the pre-bundle memory version. The round-6 child path separately reloads the same windows. Four and five same-word round-6-to-round-7 handoffs coissue on the two seeds.

The near writer for an odd item reaches through a scalar STORE. An even item reaches through lane 0 or 1 of a VSTORE. Each reaching writer reads the same physical scratch word defined by its own record VLOAD. The other 896 lanes of those 128 reaching VSTOREs never reach a physical load in the two traces. Thirteen survive in disposable Indices to exit.

## What the selector pays

The two parity vectors from rounds 5 and 6 determine the descendant. The address cone for every candidate writer stops at 256 parity outputs from each round, seven existing loads, a literal and initial scratch. That cone contains 50 ALU, three VALU and 97 FLOW issues including shared work. Candidate STOREs use fixed source operands. Destination selection and ordered overwrites determine the reaching word. Every pointer field of every item is a payload of an executed store. All 16 executed indirect jumps occur after the latest round-7 gather, so this path pays its selection through dataflow.

When the two seeds change the descendant, all 101 changed odd items change their reaching store slot. Of the 103 changed even items, 65 change their reaching slot and 38 retain the same slot while the destination base and reaching vector lane shift by one word. A changed reaching slot identifies an observed read-from relation across already executed candidates. It gives no reduction in paid service.

| Store or reload cohort | Both traces |
|---|---:|
| Round-7 reaching STORE slots | 256 |
| All round-7 pointer-bearing STORE slots | 896 |
| Round-6 reaching STORE slots | 256 |
| R6 reaching VSTORE slots that also write an R7 candidate | 128 |
| Issued slots supplying a reaching word to both the R6 and R7 reloads | 0 |
| R7 candidate slots supplying a reaching word to neither reload | 512 |
| Union of round-7 pointer-bearing and round-6 reaching STORE slots | 1,024 |
| Bank VLOADs across both rounds | 64 |

The 896 pointer-bearing slots are 512 scalar STOREs and 384 VSTOREs. Of the VSTOREs, 307 carry pointer words from one item, and 77 carry pointer words from two items. They also carry child words and collateral values. The reaching graph distinguishes a real child/pointer use from a word written only incidentally. All candidate destinations stay within the Indices/Values slab on the two executions. Values-hosted records and collateral writes depend on the later output stores. The sampled raw reference changes 518 protected words. The separately certified frozen-frame repair pays 51 cycles and reaches 912. Its proof permits arbitrary initial Indices and is scoped to the seven-word ABI. Both compiler tapes preserve the sampled protected frame. [Certified frozen-frame repair](../public-861-frozen-frame.md)

On both traces, the writes that actually delivered the round-6 children and the writes that actually delivered the round-7 pointers were disjoint at the instruction-issue level. Although 128 child-delivering VSTOREs also carried candidate pointers, later writes or different destinations determined the pointers actually reloaded. Of the 896 pointer-bearing instructions, 512 (384 scalar and 128 vector) supplied neither final bank read. Eliminating such a store would require checking the other inputs, intermediate memory readers and final memory contract. A compiler can price a wide store as both a child delivery and a speculative pointer write without assuming its pointer survives. The two traced executions support that distinction.

## Compiler candidate

An intact record vector with a selected pointer in source lanes 3 through 6 writes both neighboring cells when its destination shifts to align the selected word. Two adjacent bank owners using that shape would each have to overwrite the other before its own final write, which yields a cycle. Eight-way ordinary VSTORE coalescing therefore requires a new payload pack or new per-word ownership. The reference's effective lanes 0 and 1 demonstrate a different shape. An upstream transform can propose shifted source windows and scalar overlays, derive footprints for every predicate arm and accept the packing only when all live words have the intended last writer. The opportunity includes vector stores that supply an early child plus a pointer field, a read-old/overwrite-new edge at bank handoff, and reusable leases for collateral destinations.

`packet_grandchild_bank` already recognizes the four packet fields and two predicates in straight-line SSA. Extend its lowering with a packed store candidate guarded by word-version proof over the two reloads. Use `TemporaryMemory` for backing and recheck footprints, ordering and final Values across both layouts. Keep `loaded_address_field` as the subsequent equality-based address substitution. This inputs a native record and native predicate definitions into the compiler. The tape and its instruction dates serve solely as study inputs.

The reference union counts 512 fewer stores than the 1,536 child and pointer scatter stores in the native seven-field study. The difference is a layout hypothesis, not a transplant estimate. The native design places the D5 record in protected Tree to keep its full D7 stage in the slab, while the reference reverses the major tenancy and writes protected header and Tree words. The measured seven-field native result with 22 reconstructed packs costs 1,789 LOADs, 923 FLOW and 51,969 pooled arithmetic lanes. It still exceeds an 860-cycle resource budget by 69 LOADs, 63 FLOW and 369 arithmetic lanes even if the STORE improvement transfers. A separate layout or addressing gain is required. [Native seven-field restoration study](https://github.com/jmalicki/anthropic-perf-eval/blob/36b41e68/docs/research/temporal-seven-field/README.md)

## Replay

Run from the repository root with the local pinned external reference artifact. The checker emits aggregate results and does not include or extract reference code.

```sh
PYTHONPATH=.:docs/research/packet-recoding-proof \
python -O docs/research/loaded-pointer-cohorts/trace.py \
  /path/to/861.kernel.json \
  docs/research/interleaved-pooled-retiming/dual16-887.json.gz \
  docs/research/interleaved-pooled-retiming/ordinary-883.json.gz \
  --profiles
```
