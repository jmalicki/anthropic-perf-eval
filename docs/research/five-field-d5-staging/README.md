# Wide staging for five-word D5 records

Twenty VSTOREs build all 32 five-word records on the exact 888-cycle reversible D7 layout's startup calendar. The last store issues at tick 62, twelve ticks before the last admissible setup store at tick 74. The paid variant preserves **all 1,136 native scratch live-outs** at their original locations at tick 75. It adds 71 ALU and eight STORE issues against the old startup and keeps every existing LOAD, VALU and FLOW issue. The old consumer interface would have to change before the new table could replace the one used by the full kernel.

| Producer region through tick 74 | ALU | VALU | LOAD | FLOW | STORE | Peak live scratch |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Original 888 startup | 728 | 413 | 142 | 75 | 34 | |
| Five fields with independent prefix allocation | 783 | 413 | 142 | 75 | 42 | 735 |
| Five fields with the native scratch outputs pinned | **799** | **413** | **142** | **75** | **42** | **1,150** |

The regions construct and check the native startup memory and scratch boundary. They do not execute the new R5 address producer or R6 through R9 consumer path. The [receipt](receipt.json) records the actual issue dates, the two ordered prefix digests, and the allocation failure described below.

## Reuse the original paid inputs

The old 12 VSTOREs cover 96 packed D5 words. Their 96 masked Tree values already have exact independent scratch producers. The new rows keep them as fields 0–2 and use fields 3–4 for the lower addresses of the two possible D7 record pairs. For row `r`, field `3+s` holds `Tree + 119 + 12*r + 6*s`. The output spans Index `[24,184)` and the protected inverse backing begins at Index 184.

A store binds the eight reaching versions in a block to consecutive scratch lanes. Weighted affinities combine those constraints with the existing vector operand adjacencies. They allow placement of the 96 existing values directly in the required VSTORE lanes, including blocks crossing row boundaries.

The two ABI analyses recover 17 already-computed anchor values. The remaining 47 use an existing ABI-relative seed plus one of the existing scalar constants 6, 12 and 18. Twelve of the required VSTORE addresses also already have an exact portable version. The remaining eight use an old block address plus the existing 64. These 55 scalar additions and the eight additional VSTOREs are sufficient when the prefix allocator may choose its own output bindings.

Sixteen of the ready anchors double as native raw Tree restore address versions and must hold their original registers through the boundary. Joining them directly into the new packed operand can force another lane to overlap an independent live native word. The pinned variant produces a separate version for each of those 16 anchors from the earliest exact already-paid base and displacement. It avoids the overlap at the same 75-cycle horizon and adds no generic packing copies. A whole-source attempt that retained the original tail allocation constraints and tied all 160 words without rematerialization reached a peak of 1,436 live words but failed the available contiguous scratch allocators. The peak alone does not prove an allocation. The failure does not rule out every placement.

## Check the real boundary

The verifier follows every retained scratch read to its intended definition in the emitted prefix. It then checks the memory addresses of the old prefix loads on both ABIs and tracks byte-exact origin-plus-mask contents for all newly placed fields. No surviving old read needs data from the changed region before the boundary. All memory outside the new D5 table matches the original prefix. Full-width unsigned values replay on seeds 123 and 9241 under both ABIs. The pinned replay also compares every original native live-out scratch word.

The candidate gives a paid starting point for carrying one selected base across R6. If that removes one R7 FMA per group, the immediate arithmetic budget is `26 + 256 − 71 = 211` fewer lanes than ordinary 883, before the cost of restriding R5, transporting the selected bases, and adjusting R9 consumers. To exceed a 200-lane saving, those changes can spend at most ten more lanes. In particular, using a fresh per-group affine conversion for the new R5 stride would exceed this allowance. [Reversible D7 source and anchor census](../in-place-d7-permutation/README.md)

## Reproduction

Generate the verified lean 888-cycle tape with the reversible D7 study, then pass it to this script. The optional output is the prefix whose native live-out registers match the original calendar.

```sh
study=docs/research/five-field-d5-staging
PYTHONPATH=.:docs/research/reference-stage-gap:docs/research/in-place-d7-permutation \
  python "$study/pack.py" "$OUT/affine-888.json" \
  --emit "$OUT/d5-five-field-prefix.json"
```
