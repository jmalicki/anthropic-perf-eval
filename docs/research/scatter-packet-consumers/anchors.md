# One stored pointer and two affine corrections

The aligned producer supplies P(q) = slab + 16r + 8 − 4q for each parent row r and q = 2h + l. The two hash digits h and l are the same Boolean operands used by the ordinary source selectors. P00−8h−4l equals the original selected pointer for every row and every combination of bits, modulo the machine word size. This exact pointer supplies both the D7 gather and the R9 address subtraction. The following complete tapes retain the seven-field producer, including the time and resources to construct all four pointer fields.

| Consumer | Raw cycles | Compacted cycles | ALU | VALU | LOAD | STORE | FLOW |
|---|---:|---:|---:|---:|---:|---:|---:|
| Ordinary original | 883 | 883 | 10471 | 5273 | 1655 | 95 | 861 |
| Four stored pointers, scatter both selections | 1833 | 1377 | 10533 | 5211 | 1728 | 1698 | 870 |
| Two stored pointers, scatter high choice, apply low digit | 1515 | 1308 | 10533 | 5244 | 1729 | 1186 | 806 |
| One stored pointer, scatter children, apply both digits | 1421 | 1250 | 10533 | 5277 | 1730 | 930 | 806 |
| One stored pointer, ordinary D6 selects | 1235 | 976 | 10533 | 5276 | 1698 | 418 | 845 |

The first three scatter alternatives retain eight-lane uniform discard addressing and the same complete D6 bank transaction. Their compacted counts include the verified discard-word edge relaxation. The last row keeps the original D5 register destinations, root XORs and both native vector child selectors per group. Immediately after a D5 VLOAD it copies the fourth loaded word to that lane's real bank address with one scalar STORE. The eight completed lanes are reloaded once. The original high and low predicate versions apply the two corrections. Both signed constants are loaded and broadcast once, shared by all 32 groups.

The last row uses two eight-word restore-backed banks in Tree[159,175). Groups 1 and 2 overlap in the original gather calendar, at original ticks 81–84. All other groups' gather spans fit one pack. Assigning a pack from the first gather through the reload after the last gather prevents a later group from clobbering an unconsumed lane. The original producer backs up and restores both packs. The last row has no dummy writes. Physical scratch recoloring verifies the producer of every read. Each reported tape is symbolically checked for memory bounds and protected-frame restoration on both supported headers with initial indices zero. Four complete executions per header verify the output Values against the reference.

A 860-cycle budget supplies 10320 scalar and 5160 vector arithmetic issues. The last tape exceeds these capacities by 213 scalar and 116 vector issues, or 1141 pooled scalar-equivalent lanes. It has room for 22 additional LOADs at that horizon. Rebinding alone between one vector and eight scalar issues cannot recover the pooled deficit. The fixed-engine floor for this paid tape is 880 cycles. These bounds concern this instruction mix.

Run anchors.py with the original ordinary native archive and the import paths in README.md. The eight measured arms are retained in anchors.jsonl. Pass --write-stream with a new file path to save the full 1235-bundle program for independent retiming. The comparable four-pointer arm is reconstructed by aligned.py.
