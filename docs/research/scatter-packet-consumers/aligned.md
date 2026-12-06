# Aligned pointer fields and a single discard address

The aligned seven-field producer shifts the three D7 payload words one lane within each four-word record. Its lookup address increases by one. Subtracting one from both R9 bias constants preserves the R9 and R10 addresses. Sixty-four stored pointer fields now share existing setup store addresses. All measured variants below use the same real aligned producer, two restored bank packs and complete unmodified reference Machines.

| Discard addresses | Serialized | Compacted | ALU | VALU | LOAD | STORE | FLOW |
|---|---:|---:|---:|---:|---:|---:|---:|
| Eight private lanes | 1839 | 1383 | 10533 | 5210 | 1728 | 1698 | 877 |
| One shared word | 1833 | 1415 | 10533 | 5211 | 1728 | 1698 | 870 |
| One shared word with dead writer edges removed | 1833 | 1377 | 10533 | 5211 | 1728 | 1698 | 870 |

The bank prologue moves to the first bank use so its address vectors can share physical scratch with earlier live values. Both programs fit 1536 words. One broadcast of Tree+167 supplies all dummy addresses, saving seven FLOW additions and adding one VALU instruction. The bank and dummy still occupy two original saved packs, so this change saves no restore store. The fixed engine-count lower bound for the uniform tape is 878 cycles, from 10533 scalar ALUs at twelve per cycle.

The conservative middle row orders possible writes to Tree[167] in source order. The last row permits reordering those writers. The finite-set address analysis on both header layouts finds exactly one possible read there, the original raw snapshot at tick 45. There are 512 intermediate writer bundles beginning at 117. The final writer at 1813 definitely overwrites the word and the all-input provenance check verifies its entry value at exit. Each intermediate store keeps its read-before-write dependency on the snapshot and its strict precedence to restoration. All dependencies on real bank addresses and versioned scratch survive, even for stores whose possible destinations include both the real bank and discard word. Thus concurrent discard writes or an arbitrary final discarded value cannot affect an observed memory read. Compaction still preserves source bundle membership.

Run aligned.py with the same archive and paths as full.py, plus the aligned seven-field producer. The five records in aligned.jsonl include physical digests, scratch verification, all-input protected-memory checks and whole-Machine reference outputs (both headers and four seeds each).
