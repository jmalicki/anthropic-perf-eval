# Four stored record starts with compact child records

The seven-word D5 rows contain the two child values, four actual D7 compact record starts and the D5 node. Each D7 row supplies its node and both D8 children. The source combines #893 at 1e243c41 with the packed bank lowering from #889 at 24024efd. The compact #893 original takes 885 cycles with its protected Tree. The full four-start register and packed controls both move D7 onto the original Tree band and lease the same D5 slab. They allow changes only to the 384 Tree words and the Indices input. The two headers and seeds 123 and 9241 passed the physical verifier and output comparisons in each emitted arm.

| Full lowering | Cycles | Arithmetic lanes | LOAD | FLOW | STORE |
|---|---:|---:|---:|---:|---:|
| Compact protected original | 885 | 52,737 | 1,656 | 850 | 95 |
| Graded tree placement only | 887 | 52,739 | 1,707 | 850 | 95 |
| Eight register groups | 892 | 53,025 | 1,702 | 859 | 111 |
| Same eight groups, packed banks | 1,051 | 52,953 | 1,726 | 858 | 399 |
| All 32 register groups | 917 | 53,380 | 1,699 | 907 | 111 |

The packed arm spends 288 extra stores and 24 extra loads to release 72 issued arithmetic lanes across eight groups. The eight continuation reloads both directly address 64 D7 record VLOADs and feed eight R9 multiply-adds. All arms retire the 256 ordinary D8 gathers. Sixteen of the 128 staged pointer words share the exact SSA register used for a D7 setup VSTORE address. The trace receipt identifies both endpoints. Every third of 48 D7 setup addresses qualifies. Physical 32-bank emission failed scratch allocation.

The reduced portfolio admits either register or bank independently for two groups, four separately lowered graphs, 0.25 deterministic units per graph. Best is 621 cycles with union lower bound 365. The fixed register and two-bank controls each received one deterministic unit and returned 621/366 and 622/365.

The protected inverse variant recovers the original Tree by reading staged fields, undoing the tag and restoring original heap order. It needs 48 readbacks, 384 scalar XORs and 48 restoring stores for a 128-row target, without preserving 384 original words until release. A protected reduced ten-group control checks two ABIs, two random batches and a batch covering all target rows. Register gives 320 cycles and two banks give 347. On the full eight-group graphs the native allocator refuses contiguous windows of 15 words for the register variant and 14 words for the bank variant. These are allocator outcomes with this lowering.

Run from the repository root using the built native extension on PYTHONPATH and an output path on the task volume.

```sh
python docs/research/compact-four-cursors/full.py mutable-reg 8 ../reg8
python docs/research/compact-four-cursors/full.py bank-mutable 8 ../bank8
python docs/research/compact-four-cursors/trace.py ../bank8/ssa.json
python docs/research/compact-four-cursors/reduced_restore.py
python docs/research/compact-four-cursors/portfolio.py
```
