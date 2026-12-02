# What the native 890 compiler must change to reach 859 cycles

The 890-cycle full native kernel executes 53,086 arithmetic lanes at height 10, batch 256 and 16 rounds. Each bundle can issue 12 scalar operations and six eight-lane vector operations, for 60 arithmetic lanes. At unchanged work even perfect packing takes at least 885 cycles. An 859-cycle kernel therefore needs to remove or move off arithmetic **at least 1,546 lanes**, plus one more lane for each arithmetic slot left idle in its new schedule. The current schedule leaves 314 arithmetic lanes idle. Its 860 FLOW operations also require at least one fewer FLOW issue, while its 1,659 LOADs fit within the 1,718-slot budget. These are necessary counts for this emitted workload. Each alternative still needs legal dependencies, memory and scratch placement. [Native record and strict replay](https://github.com/jmalicki/anthropic-perf-eval/pull/347)

The lane tracer replayed the native 890 and 891 instruction streams and the archived public 861 on frozen seeds 123 and 9241. All 27 arithmetic lanes retired by sharing the discard window were constant or setup work. The 890 and 891 native role counts are identical on both seeds. Two groups of operations account for most of the arithmetic gap to the public reference. This reference uses a different memory frame.

| Executed work on seed 123 | Native 891 | Native 890 | Public 861 |
|---|---:|---:|---:|
| Index and address arithmetic | 2,064 | 2,064 | 1,248 |
| Dispatch key arithmetic | 0 | 0 | 16 |
| Selecting or routing the node payload | 640 | 640 | 12 |
| Broadcast | 232 | 232 | 48 |
| Constant or setup | 258 | 231 | 244 |
| All other arithmetic | 49,919 | 49,919 | 49,931 |
| **Total arithmetic** | **53,113** | **53,086** | **51,499** |

## Native experiments

1. **Select one child before XOR.** The 890 spends 192 routing lanes in round 4, 256 in round 6 and 192 in round 15. Start with the round-6 child and round-7 grandchild from the same packet. Keep one checked sink, reuse the first predicate's bank addresses, and charge the extra reload and conditional stores. Build the existing route and the alternative from the same SSA inputs. Vary which eligible groups use the alternative, and retain the existing lowering for the others.
2. **Carry a physical pointer across depths.** Native round 5 spends 512 address lanes to the reference's 256. Native round 8 spends 512 to the reference's zero. Start with a native depth-5 record whose layout permits one multiply-add from the earlier packet address. Give its fourth field to a depth-7 anchor and charge every instruction that builds, transfers or reloads that field. Before accepting an address transformation, verify its reachable addresses and full vector-read windows under the native memory contract. Measure the combined depth-5 through depth-9 graph to catch work shifted to a later round. [Address trace and checked layout](../studies/packet-fma-recurrence.md)
3. **Recompute the budget after combining the two.** Even granting removal of all 640 native payload-routing lanes and the entire 768-lane round-5/8 address difference still leaves **138 arithmetic lanes** beyond the 859 capacity before endpoint losses or replacement work. The next measured opportunity is the 232 broadcast lanes and their producers. Charge setup once per surviving consumer set. Test whether the joint graph can retire a broadcast or a pointer definition after its last user disappears.

Count the full kernel first, then compare simulator cycles across matched greedy settings. Use deterministic time for any CP-SAT budget. Preserve the existing native score as a candidate at each step. A record contender needs strict frozen grading, the intended frame, both-layout replay, and its reproducible plan.

## First full-kernel result from the routing experiment

A native emission for groups 1 and 2 shares the first-predicate routing addresses between the round-6 child and round-7 grandchild. Under the same plan settings it passes strict frozen grading at **889 cycles** and preserves the frozen frame. Both-layout simulation and symbolic dataflow also pass. The full lane tracer measured 53,070 arithmetic lanes on seeds 123 and 9241. All 16 retired lanes were in round-6 child routing, which fell from 256 to 240. Total FLOW fell from 860 to 858. LOAD rose from 1,659 to 1,661 and STORE from 1,087 to 1,119. Peak live scratch fell from 1,504 to 1,483 words. [Native lowering and 889 recipe](https://github.com/jmalicki/anthropic-perf-eval/pull/351)

That leaves **1,530 arithmetic lanes** to remove or transfer before an 859-cycle execution can fit, even with ideal packing. Groups 1 and 2 are a measured schedule choice. The result does not project savings to the other 30 groups.

## Reproduce the lane census

Use the saved native kernels from the two pins in PR #347 and the pinned public instruction archive.

```sh
python -m scripts.lane_role_attribution "$NATIVE_890" "$NATIVE_891" "$PUBLIC_861" \
  --seeds 123 9241 --markdown --names native890 native891 public861
```

The reference differs between seeds by up to four lanes among setup, preprocessing and dead work. Its two address rows, routing row and total above match on both seeds. The tracer's classification and dependence rules are described in the [earlier role attribution](lane-attribution-895-vs-public.md).
