# Selecting a child from overlapping packets

The native child-first control uses the existing packet tables and eight per-lane record loads. It swaps the first three fields from [parent, true child, false child] to [true child, false child, parent]. All 96 group consumers in rounds 4, 6 and 15 see the new order. The complete control takes 896 cycles and peaks at 1,485 live scratch words. The incumbent takes 895 cycles and peaks at 1,533. Both pass the strict frozen suite.

## Four-lane breakpoint

The fixture compares the actual first public parity stream with the matching typed output from the native child-first control. Coordinates below are zero-based issue cycles. On seeds 1 and 7 both branch values occur. Every lane's loaded parent, parent value at consumption, selected child and final child XOR match the independent tree traversal. Each source uses its own predicate polarity. The trace client pins the public tape digest. The compiler choice discovers its packet producers, registers and consumer through SSA.

| Round 4, group 0, even logical lanes | Public 880 | Native child-first |
| --- | --- | --- |
| Four eight-word loads | 37, 38, 39, 40 at scratch 742, 744, 746, 748 | 61, 62, 63, 64 at independently allocated destinations |
| Four parent XORs read field 2 | 38, 39, 40, 41 | 65, 65, 65, 65 |
| Child readout | One parity VSELECT at 51, four XORs at 52 | Eight arm XORs at 74–75, one full-group VSELECT at 76 |

Using the original 895 tape as the native input to the same command gives even-lane loads at 49–52, parent reads at 53, eight arm XORs at 64–65 and the select at 66. That tape stores the parent at field 0 and its children at fields 1 and 2. Both seeds also agree with the same traversal at all four observed outputs.

The public parent read sees the previous packet even when the next VLOAD rewrites that scratch word in the same bundle. Three of the four native parent reads miss that deadline if the public overlap is imposed on the issued native calendar. The odd stream also passes at the same four load times, with child select at 52 and XOR at 53. Across all eight lanes, both forms use eight loads and eight parent XORs. Child assembly changes from sixteen XORs and one select to eight XORs and two selects. The per-stream comparison shares the native select between both parities. [Pinned public source](https://github.com/Sakauma/my_original_performance_takehome/tree/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d) · [Prior standalone replay](shallow-overlap-consumer.md)

## Optional physical refinement

The ordinary packed and banked native providers remain available. A half-select provider has the same typed ports and requires adjacent fields 0 and 1 of eight distinct packets, a shared incoming XOR operand per lane, identified parent reads, and a fixed scratch binding. The current physical lowerer uses 48 unused scratch words. It inserts two parity selects and eight final XORs, and can reschedule parent XORs into free native slots. The readout scheduler can place either parity select or any individual XOR into an existing bundle and can insert up to three bundles before each original bundle. It fixes parent placement first. On all eight admitted native groups, the minimum remains two extra readout bundles. The small regression fixture admits both selects and all eight XORs in existing slots. Whole-program symbolic replay checks the complete final memory and ordered memory access addresses on all defined inputs against the child-first tape. Scratch is private at program exit. The stage can return UNKNOWN and retain the old cover.

| Matched round 15 group | Extra parent bundles from CP-SAT | Actual cycles | ALU | VALU | LOAD | STORE | FLOW |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Control | 0 | 896 | 10,622 | 5,331 | 1,684 | 1,087 | 846 |
| 6 | 0 | 898 | 10,614 | 5,331 | 1,684 | 1,087 | 847 |
| 0 | 1 | 899 | 10,614 | 5,331 | 1,684 | 1,087 | 847 |
| 1 | 2 | 900 | 10,614 | 5,331 | 1,684 | 1,087 | 847 |

All three emitted tapes pass the official eight-input strict suite. Their complete memory outputs are symbolically equivalent to the same 896 control. The stage binds one selected group at a time. Fixed VLOAD times and one available insertion point before each original bundle admit groups 0, 3, 5 and 10 with one parent bundle and groups 1, 2 and 11 with two. The emitted examples are the first group at each distinct proved cost.

A second CP-SAT diagnostic allows each of the eight loads to move inside its unchanged address-definition and store epoch, within twelve cycles of the group window. It releases both old XOR arms and all eight parent XORs. With surrounding ALU slots and physical destinations pinned, only group 6 fits. With ALU capacity relaxed, nine groups fit (0, 1, 2, 3, 5, 6, 8, 10 and 11). Relaxing only parent destination lifetimes still admits just group 6. Relaxing both admits all 32. These are necessary parent-window checks. They exclude interference between moved parent instructions and omit final readout, so only complete materializations above certify code. The data point to ALU occupancy plus scratch rebinding for the remaining 23. A different instruction, ordering or allocation can move those boundaries.

## Aggregate resource relaxation

Assume all 96 groups can use either the half-select for one extra FLOW or a retained single arm for one extra LOAD and eight STORE. Each receives eight arithmetic lanes of credit. The single-arm assumption makes the eight alternate-arm copies free. The measured one-arm native provider still pays for those copies and address construction. The model fixes other work, ignores all setup and dependencies, pools scalar/vector arithmetic at sixty lanes per cycle and allows arbitrary repacking. The double-bank form uses more ports for the same credit.

| Actual 895-cycle input | Hypothetical cycle limit | Maximum groups under port budgets | Arithmetic lanes still over capacity | Unused arithmetic lanes |
| --- | ---: | ---: | ---: | ---: |
| Original | 875 | 95 | 10 | 0 |
| Original | 876 | 96 | 0 | 58 |
| Woven constants | 874 | 93 | 69 | 0 |
| Woven constants | 875 | 96 | 0 | 15 |
| Original | 860 | 50 | 1,270 | 0 |
| Woven constants | 860 | 51 | 1,245 | 0 |
| Woven plus scalar | 860 | 51 | 1,229 | 0 |
| Original | 850 | 20 | 2,110 | 0 |
| Woven constants | 850 | 21 | 2,085 | 0 |

Original arithmetic demand is 53,270 lanes, with 1,684 LOAD, 1,087 STORE and 846 FLOW. The two woven tapes respectively use 53,253 and 53,237 arithmetic lanes, with 1,683 LOAD each and unchanged STORE/FLOW. The aggregate floors are 876, 875 and 875 in this optimistic model. Feasible count rows leave placement and computation of the credited free arm open. More radical layout or instruction changes can change the fixed work.

## Reproduction

Use the repository Python environment and build the native extension for this checkout. The native build uses the archived graded address plan. Supply the public 880 tape generated by the public replay adapter and either woven input to inspect its counts.

```sh
python -m scripts.research.packet_half_select build "$OUT"
python -m scripts.research.packet_parity_fixture "$PUBLIC_880" "$OUT/child-first.kernel.json" "$OUT/child-first.ssa.json"
python -m scripts.research.packet_parity_fixture "$PUBLIC_880" "$OUT/child-first.kernel.json" "$OUT/child-first.ssa.json" --parity both
python -m scripts.research.packet_half_select refine "$OUT/child-first.kernel.json" "$OUT/child-first.ssa.json" "$OUT/half"
python -m scripts.research.packet_half_select refine "$OUT/child-first.kernel.json" "$OUT/child-first.ssa.json" "$OUT/joint" --schedule-readout
python -m scripts.research.packet_parent_mobility "$OUT/child-first.kernel.json" "$OUT/child-first.ssa.json" --round 15
sh scripts/check_upstream.sh --strict --kernel "$OUT/half/half-parent-1.kernel.json"
python -m scripts.research.child_layout_frontier "$BASELINE" --groups 96 --limits 875 876 860 850
python -m pytest -q tests/test_child_layout_frontier.py tests/test_packet_layout_frame.py tests/test_packet_half_select.py
```
