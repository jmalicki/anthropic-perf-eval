# Stream one genuinely stored field

The four-word D5 records are left, right, root and P00. All 32 P00 words equal existing D7 staging store addresses, so the producer retains those exact definitions. Each D5 gather supplies its own anchor from lane three. Both ordinary native D6 child selectors continue to consume the original D5 registers, and the two address corrections use the original high and low hash digits. The −4 coefficient comes from the producer and one vector addition forms −8 for all 32 groups.

| Complete physical program | Cycles | Compacted | ALU | VALU | LOAD | STORE | FLOW |
|---|---:|---:|---:|---:|---:|---:|---:|
| Ordinary source | 883 | 883 | 10471 | 5273 | 1655 | 95 | 861 |
| Seven-field producer with streamed P00 | 1235 | 976 | 10533 | 5276 | 1698 | 418 | 845 |
| Four-field producer with streamed P00 | 1222 | 964 | 10477 | 5274 | 1689 | 392 | 845 |
| Same producer, bank operations in open source slots | 925 | 921 | 10477 | 5274 | 1687 | 392 | 865 |
| Same slots, extend native high-bit scratch versions | 925 | 921 | 10477 | 5274 | 1687 | 392 | 843 |

Placing stores checks a source lane is still available until issue. A reload waits for every lane to be stored and runs before the next bank owner or the high-digit use. Additional bundles cover exhausted ports. The two restore-address definitions at Tree+159 and Tree+167 supply lane zero directly. The other fourteen addresses are computed after their base definitions and before the first bank use. The compacted calendars preserve whole bundles and use conservative memory alias dependencies for both headers.

In 22 groups the original high operand’s register is reused before the chosen FMA slot. A vector select can capture −8 or zero using the original high-bit version. A separate arm gives that input version an exclusive virtual scratch allocation and verifies each old dynamic producer before substituting the FMA. It checks the high operand and coefficient remain unchanged through that FMA. Recoloring fits the resulting tape into 1536 actual scratch words. The final arm removes all 22 capture selects and preserves the 921-cycle tape.

The fixed issue floor is 879 cycles, from 5274 VALU instructions at six per tick. At 860 the binding exceeds scalar capacity by 157 and vector capacity by 114, a total of 1069 pooled scalar-equivalent lanes. The final arm leaves 33 LOAD slots at that horizon. These measurements include setup stores, both bank backups/restorations and all 32 groups. The two headers’ full protected-memory provenance checks and eight reference-output Machine executions per arm are recorded in slim.jsonl.

Run slim.py using the same original archive and import paths as anchors.py. The optional --write-stream and --write-embedded destinations must be new files. They respectively export the 1222-bundle serial case and 925-bundle version-extended case as canonical JSON gzip archives.

The dynamic index/address lane profile agrees between the original 883 and
the serialized 1222-bundle slim arm for seeds 123 and 9241. Those runs keep
448 lanes in R5, 512 in R7, and 512 in R9. The public 861 trace uses 256, 0,
and 256 in the same rounds and seeds. This separates the shape’s smaller
bank issue count from changes to the address arithmetic itself.
