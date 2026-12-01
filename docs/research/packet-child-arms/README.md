# Per-group packet child assembly

The 895-cycle graded body feeds the same eight per-lane record VLOADs into both arms of 96 selectors. All 32 groups in rounds 4, 6 and 15 take fields 1 and 2. Each lane XORs both possibilities with the same incoming value before selecting. The native alternative assembles either child arm or both in a leased eight-word window, then XORs the selected vector with the incoming value. A single banked arm keeps eight ordinary scalar copies for the other arm. All forms reuse the existing record setup and gathers.

The native selector checks for exclusive identity-copy arms and a matching XOR before applying the existing PACK-XOR transformation. Each selected arm issues eight scalar stores and one vector reload. Two arms reuse the bank sequentially. The memory dependency pass orders the first reload against the second overwrite. The lease proof requires a later covering write and checks intervening observers. Address construction reuses proved available scalar pointers when present.

## Reproduction

Build the release extension from this checkout using the repository build script. Run the following command from the project root with the project Python environment active. The default selects the final matching SSA producer. The optional `--site ROUND GROUP` arguments choose any discovered pair.

```sh
python -m scripts.research.check_packet_child_arms /tmp/packet-child-study --strict --prove
```

The command rematerializes the archived address choices after each graph change, writes the exact physical tape and SSA for every result, checks both reference simulators' values and frame, and retains the original cover. The `--strict` flag runs the official frozen tests. The `--prove` flag compares transformed SSA to the original on both supported header layouts. The values-only frame includes memory outside the index array.

| Final group, round 15 | Cycles | Peak scratch words | ALU | VALU | LOAD | STORE | FLOW |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Original fused arms | 895 | 1533 | 10614 | 5332 | 1684 | 1087 | 846 |
| True arm through memory | 896 | 1460 | 10621 | 5332 | 1688 | 1095 | 846 |
| False arm through memory | 896 | 1460 | 10621 | 5332 | 1688 | 1095 | 846 |
| Both arms through memory | 896 | 1460 | 10621 | 5331 | 1689 | 1103 | 846 |

Every alternative shown passes the upstream strict suite. Temporal SSA equivalence proved the values-only frame under both supported headers. In the dual-arm case the whole program saves one arithmetic lane after setup. The 73-word change in peak live words is measured in the complete greedy calendar.

## Stage 1 scope

`solver.count_bounds.child_arm_layouts.discover` recognizes the shared XOR input and the two fields of the same record from actual SSA definitions. `project` exposes a typed output for each group and four local providers. `materialize` turns a cover into `child_arm_banks` options for the native builder. The count relaxation omits the common select, bank addresses, scratch occupancy and ordering edges. Native compilation must check each lease and schedule the resulting graph. The default reproduction retains all forms for refinement, including options above the local count minimum.

With other operation counts fixed and setup free, each dual-arm site saves at most eight arithmetic lanes and adds two LOAD plus sixteen STORE slots. At 860 cycles the 895 body has 36 spare LOAD slots, permitting at most 18 such sites and 144 gross saved arithmetic lanes against a deficit of 1,670. At 850 the corresponding limits are eight sites and 64 lanes against a deficit of 2,270. An independent rewrite that retires loads or arithmetic changes this calculation.

## Retained scratch fields

A public-style pair of half-selects requires four stride-two VLOAD results per parity chain and both retained child fields at selection time. For the incumbent fields 1 and 2, two adjacent load destinations already prevent such retention. Writing the higher destination last clobbers field 2 of the lower packet. Writing the lower destination last clobbers both desired fields of the higher packet. The current geometry also prevents eight stride-one writes retaining field 1 or 2 in every lane. `retained_packet_order` returns a valid order or detects the conflicting precedences for any supplied fixed placements and live fields. Its bounded differential test checks all orders for each of 125 three-packet cases.

Placing the children in fields 0 and 1 admits ascending writes for the two half-selects and makes field 0 independently retainable for a one-arm path. The explicit native record producer can describe this field order. Applying it to the legacy 895 layout requires changing shared producers and accounting for other readers of the packet. The measured one-arm alternative above therefore pays the eight scalar copies.
