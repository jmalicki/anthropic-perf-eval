# Signed four-level packet records

The compiler accepts a complete JSON record description through `packet_records`. A row has 15 distinct payload words for four successive levels. The row pitch is 15–32, and the parent and four descendant loads each read an eight-word window. The three roles are the node, left child and right child in that order. Descendant roles occupy the same relative lanes in each window. A terminal read may cross the row boundary if all eight words still fit in the declared memory region.

For a parent window at address A and two mirrored path bits f and b (one means left), the second load address is A + signed_steps[f] × (b − 2). Rust checks this equation for all four paths, checks disjoint payload words and read bounds, and rejects mixed-user or competing lookup configurations. Direct demanded child selects require lane pair (0,1) or (6,7). The latter uses descending packet load order with reversed scratch overwrite dependencies. Other field orders use the ordinary transposed readout.

From the repository root, create a proposal file with `python -m scripts.research.signed_packet_layouts propose --output proposals.json` under slot S. Replay it with `python -m scripts.research.signed_packet_layouts measure --input proposals.json --directory runs` under a build slot. The CP-SAT proposal searches pitch, aligned row base, signed step pair, all five window starts and both role permutations. Its objective favors direct child selects. The four-witness portfolio stopped at the requested count, consuming 0.200313 deterministic time. Native replay uses the 16-round, 256-item graded seed, keeping a 24-word D3 table and reusing packet addresses at D5 and D9. Every row below passed sample replay on both headers and physical dataflow verification.

| Readout | Steps (right, left) | Cycles | Arithmetic lanes | LOAD | STORE | FLOW | Scratch |
|---|---:|---:|---:|---:|---:|---:|---:|
| Direct D6/D8 | −3,+3 | 894 | 53,255 | 1,658 | 95 | 844 | 1,237 |
| Direct D6/D8 | +3,−3 | 894 | 53,263 | 1,659 | 95 | 844 | 1,283 |
| Ordinary D8, node at lane 0 | −3,+3 | 902 | 53,767 | 1,658 | 95 | 812 | 1,214 |
| Ordinary D8, node at lane 1 | +3,−3 | 902 | 53,775 | 1,659 | 95 | 812 | 1,267 |
| Separate D5/D7 incumbent | — | 884 | 52,674 | 1,656 | 95 | 860 | 1,235 |

The first row also passed strict frozen upstream grading at 894 cycles and its informational frozen-frame check. The incumbent reproduced 884. All four fused layouts used pitch 15, a parent window at row displacement 6, and a table base of 24. For the first row the four descendant starts in LL/LR/RL/RR order were 3,0,9,12. The nonmonotonic second read leaves D9 sourcing the D5 pointer. Its gather region grows from 102 to 167 vector operations, which explains 520 of the 581 excess arithmetic lanes. The prototype leaves the default compiler and official score unchanged.
