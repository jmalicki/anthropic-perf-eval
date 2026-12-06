# A reversible D7 table on the full native program

The 883-cycle native tape stores 384 encoded D7 words in its input slab. This experiment moves that table into its original Tree neighborhood, keeps the input and final Values read order, and restores all 392 affected Tree words. Coordinating the R7 pointer with its R9 continuation produces a **checked 888-cycle full kernel**. It releases **328 words of the original slab**, including **80 Index words** during the warm phase. The construction uses the common frame of seven- and eight-word layouts and needs no working-memory tail.

| Full physical arm | Cycles | ALU | VALU | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Ordinary source | 883 | 10,471 | 5,273 | 1,655 | 861 | 95 |
| Restore-only control, 45 VSTOREs | 883 | 10,471 | 5,273 | 1,655 | 861 | 140 |
| Reversible layout, separate address translations | 917 | 10,432 | 5,306 | 1,664 | 861 | 154 |
| Reversible layout, coordinated affine biases | **888** | **10,430** | **5,275** | **1,661** | **865** | **152** |

The affine arm removes 25 pooled arithmetic lanes relative to the ordinary source and 250 relative to the direct relocation. Its runtime is a constructed calendar, with no CP-SAT solve. The three physical controls replay the full workload with arbitrary unsigned 32-bit Tree and Values words for seeds 123 and 9241 on both ABIs. They check all 256 output Values and the original header and Tree. The [receipt](receipt.json) pins the exact ordered tapes and supplier shapes.

## Original reader and storage dates

Offsets are relative to the named region, and intervals are half-open. The source builds its 48 eight-word D7 blocks from ticks 44 through 103. Its 256 D7 loads issue from 104 through 769. The finite address proof gives every load all 128 starts. Each D7 record contains two children and the node at fixed offsets 0, 1 and 2. Eleven native instructions also have later scratch reads of a higher lane. Keeping the padding available preserves those reads.

The D7 source words occupy Tree `[127,511)`. Row `r` draws its node from `127+r` and its two children from `255+2r` and `256+2r`. Packing each row in that same range makes a bijection with six cycles of lengths 2, 4, 8, 11, 67 and 292. All 384 source words remain independent. Two isolated physical controls pack and invert the permutation with and without the native XOR mask. They each issue 48 data VLOADs, 384 scalar XORs and 48 VSTOREs per direction. Symbolic execution on entry-word identities verifies that each packed word is the correct original with its mask and that the inverse restores every frame word. A copy-based inverse that waits until the D7 query epoch ends would need 48 LOADs. There are only 20 LOAD holes after tick 769 within the original first 860 ticks. Moving captures earlier is possible in a relaxation granting pointer availability and unlimited live scratch.

Of 1,664 contiguous 384-word Tree intervals, 128 have no old live payload reader during the fixed D7 query epoch. Even granting free stage pointers and STORE slots, none lets every old eight-word payload source survive unchanged until its new stage can issue. The first failure in the exact source band is the store at tick 50. Its payload survives only through tick 56, while an old Tree reader still needs its destination at tick 57. The final aligned block has a distinct restore deadline. An original reader at tick 784 needs seven words at Tree offsets 504 through 510. These windows account for per-word live scratch reads, including both issues of a coissued store pair.

The last original input Values read is at tick 566, and the first final Values store is at 770. At the first D7 query, 251 original Values words have been consumed, but 248 of those cells back the live D7 table. Only three have no later native payload observer. The number reaches eight by tick 566 and stays there through tick 768. Reusing already-read Values without also moving old packet data would not supply another warm table.

## Paid relocation and inverse

Move the D7 payload to Tree `[119,503)`. Copy the old high padding into Tree `[503,511)` using the existing final input Values VLOAD. This costs one additional VSTORE. Retain the first old staged block at Index `[120,128)`: an unchanged D5 gather reads live words beyond its nominal three fields into this fringe.

The 49 aligned restore targets are exactly covered by old raw Tree VLOADs. Each already has an ABI-derived address. The restore-only control prolongs 45 original eight-word definitions and address operands. It adds 45 VSTOREs at ticks 770–792 on the unchanged original calendar, with 1,426 peak live scratch words, no new LOAD, and no new arithmetic. A physical scratch version verifier checks all 146,316 original operands. This control establishes a supplier and does not overwrite Tree with the D7 table.

The merged affine layout holds 43 raw blocks in scratch. It stores six other raw blocks to Index `[128,176)` and reloads them for restoration. These spill addresses reuse old table stage pointers. The upper 80 Index words `[176,256)` are now available, along with 248 words in the Values portion of the slab between their corrected input release and output deadlines. Lower-spill allocation attempts at four and five blocks failed the existing allocator. That does not establish infeasibility. Eight spills fit the direct address-copy control.

The forward stores reuse the address operands of the raw VLOADs for their new Tree destinations. Every stage waits for the last original live reader of its destination, and the scratch allocator extends each actual payload lane separately. Removing dead setup after rewriting the stages retires 41 original scalar ALUs in the affine arm. The remaining price is 49 restore VSTOREs, six spill VSTOREs, six spill VLOADs, the padding VSTORE, and the retained fringe store.

The native final R7 pointer feeds eight VLOAD addresses and one R9 FMA per group. The direct arm inserts one explicit vector addition per group for the translated load address so its R9 operand remains unchanged. The affine arm uses the same displacement `d` in the old R7 bias and compensates the R9 bias by `−m*d` for its original multiplier `m`. This leaves the R9 result exact in 32-bit modular arithmetic. R7 shares its old bias broadcasts with other consumers, so the replacement pays for two clones. R9's two existing broadcasts serve only the changed readers and can be reused after four scalar bias adjustments overall. Four added startup FLOW ticks and one tick for the padding join account for the increase from 883 to 888.

The checker derives actual reaching scratch versions for the emitted slots and compares every retained live memory access whose address or source could change. For a moved D7 read it checks the exact address displacement and origin-plus-mask payload across all finite addresses, not only on the sampled paths. It also checks address and frame behavior of the old native consumers on both ABIs.

## Reproduction

From the project Python environment, provide the checked-in 883 tape. The optional output path is for the verified affine layout, not the restore-only or direct controls.

```sh
study=docs/research/in-place-d7-permutation
PYTHONPATH=.:docs/research/reference-stage-gap python "$study/study.py" \
  docs/research/target860-resource/native.kernel.json.gz \
  --emit "$OUT/affine-888.json"
```
