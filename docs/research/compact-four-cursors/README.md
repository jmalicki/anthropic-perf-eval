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

## Fixed-program retiming

The 892-cycle register tape and the 1,051-cycle packed tape are both optimal for their fixed operations, engine choices and assigned scratch addresses. Keeping the emitted schedules gives feasible upper bounds. For the lower bounds, drop every main-memory edge and use only exact scratch RAW, WAR and WAW edges. Thus reordering bank writes alone cannot close the 159-cycle gap on these two tapes.

| Fixed tape | Exact critical path | Excluded makespan | Compulsory window |
|---|---:|---:|---|
| Register | 866 | 891 | 2,893 VALU issues at ticks 385–866, capacity 2,892 |
| Bank | 1,047 | 1,050 | Two FLOW issues at tick 820, capacity one, after propagation |

For the critical paths a second lift conservatively admits every unresolved memory alias on both layouts. Its longest paths are also 866 and 1,047, with 40,016 and 99,552 union memory edges. Sandwiching the actual dependencies between the two lifts pins both critical paths. In the bank relaxation, even before propagation, makespan 1,049 places 637 LOADs into 636 slots at ticks 225–542. At 1,050, saturated-window propagation and precedence force the two address VSELECTs for group 30 to tick 820. The source schedule issues them at 820 and 821. Both consume the same predicate and scratch source at 905. The second writes scratch 905 while selecting a different alternate address. The window proof prices all fixed scratch constraints; this shared word alone does not prove the makespan.

On each sampled header/seed, of 288 bank-stage store issues, 224 contain a compact D7 start in a source lane. All 192 R7 store issues and the 32 R6 wide store issues meet that test. Of the 224, 32 actually supply the R6 child reload and 64 supply the R7 pointer reload. Zero store issues supply both. This matches the public 861 observation of 896 pointer-bearing issues and 128 child-supplying issues over four times as many groups. The two readouts reuse the home sequentially. The eight R6 child reloads issue at 752–825 and the eight R7 pointer reloads at 814–910. Each class reads 32 words whose last writer is a scalar STORE and 32 whose last writer is a VSTORE. This is a concrete trace count for seeds 123 and 9241 on both ABIs.

```sh
PYTHONPATH=. python docs/research/compact-four-cursors/windows.py ../bank8/kernel.json --solve
PYTHONPATH=. python docs/research/compact-four-cursors/windows.py ../bank8/kernel.json --upper
PYTHONPATH=. python docs/research/compact-four-cursors/last_writer.py ../bank8/kernel.json ../bank8/ssa.json
```

At a matched budget of 16 deterministic units with one worker and seed zero, CP-SAT independently proved the memory-free fixed register model 892/892 in 0.01452327 units and the bank model 1,051/1,051 in 4.39105651. Both had zero branches. At two units the register model finished, while the bank solver reported UNKNOWN with raw bound 0 after 2.02820 units. The window checker independently established its 1,051 floor. The original bank tape supplies a feasible witness in the full model. The CP-SAT matching run certifies the larger relaxation, and the witnesses certify the original programs.

The compiler inputs for this study require both parent implementations. Build the native extension from commit `00bc2604fa083d2e82edbc659684d50b77394915` on the published `research/compact-four-r7` branch. That commit includes the full, graded and reduced workload drivers. For the independent post-emission checks use the scripts and receipts supplied here. Use `--deterministic 16` for the longer matched solve.

## Retiming after scratch relocation

Reassigning the existing scratch values and retiming with the original engine choices produces a 1,047-cycle tape, four cycles faster than the best retiming with the original scratch binding. Allowing 126 binary vector instructions to use eight scalar ALU issues each yields 1,044 cycles. Both are feasible schedules. Their optimality with free placement remains open.

| Scratch binding and issue choices | Cycles | ALU | VALU | LOAD | FLOW | STORE |
|---|---:|---:|---:|---:|---:|---:|
| Original | 1,051 | 8,289 | 5,583 | 1,726 | 858 | 399 |
| Recolored, original engine choices | 1,047 | 8,289 | 5,583 | 1,726 | 858 | 399 |
| Recolored, 126 shifted vector instructions | 1,044 | 9,297 | 5,457 | 1,726 | 858 | 399 |

The reproducer pins the source tape and preserves each chronological memory write epoch and its intervening reads. It checks the original reaching writer and destination lane for all 147,721 scratch-word reads, checks slot capacities after lowering and replays the emitted tape. For both ABIs on seeds 123 and 9241, the entire final memory matches the 1,051-cycle source and the output Values match the reference kernel. All three tapes use 52,953 arithmetic lanes. With the new placement and this conservative memory ordering, the critical path is 960 cycles before the retimer accounts for engine capacities.

```sh
PYTHONPATH=. python docs/research/compact-four-cursors/recolor.py ../bank8/kernel.json ../recolored
```

The driver writes all three improving physical tapes and a receipt with instruction digests, engine counts and replay results. Its 1,044-cycle output reproduced the independently generated tape byte for byte.

[Temporary bank placement and full-cohort arithmetic floor](bank-placement.md) compares one through eight backing banks and prices the transformed 32-group SSA before scratch allocation.
