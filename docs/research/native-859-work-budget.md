# Native compiler work budgets for 861 cycles and below

## Full-program comparison at 880

The packed native 880 issues **1,123 more arithmetic lanes** than the public 861. Their respective unused arithmetic capacity is 178 and 161 lanes. The 19-cycle difference is therefore 1,123 lanes of additional work plus 17 lanes of additional idle capacity. Even perfect arithmetic packing of the current workload needs 878 cycles. [Native 880 archive and replay](https://github.com/jmalicki/anthropic-perf-eval/pull/506) · [Public program provenance](public-kernels/README.md)

All rows below used height 10, batch 256 and 16 rounds on the frozen simulator. Both seeds, 123 and 9241, gave these exact counts. A vector arithmetic slot issues eight lanes. FLOW includes executed jumps.

| Executed work | Native 880 | Public 864, straight-line | Public 861 |
|---|---:|---:|---:|
| Arithmetic lanes | 52,622 | 51,665 | 51,499 |
| Index/address lanes at rounds 5 / 7 / 9 | 448 / 512 / 512 | 256 / 256 / 256 | 256 / 0 / 256 |
| Broadcast lanes | 232 | 48 | 48 |
| LOAD / STORE / FLOW issues | 1,658 / 95 / 859 | 1,688 / 530 / 851 | 1,684 / 1,434 / 849 |
| Arithmetic capacity remaining at 861 | −962 | −5 | +161 |

The three highlighted address differences relative to 861 total **960 lanes**. Even matching all three would leave the compiler two lanes over the 861 capacity before packing losses. The same comparison against the straight-line 864 gives 704 lanes. Its broadcast difference contributes another 184. These are counts of different operations in measured programs. Any replacement must also pay for its tables, constants, payload selection and next-round address.

### What the public programs do with STORE

The provenance trace follows each executed memory load's base register back to its producer. It counts one issue for a vector load even when several lanes consume the loaded data. The table counts loads whose base came directly from a reloaded word, or from one arithmetic operation with at least one such operand. In both cases the traced reload read a version written earlier by the same kernel. An input pointer fetched from the original header earns no credit.

| Dynamic path into an issued VLOAD address | Native 880 | Public 864 | Public 861 |
|---|---:|---:|---:|
| Reloaded word directly supplies the address | 0 | 0 | 256 |
| Reloaded word feeds a multiply-add supplying the address | 0 | 256 | 0 |
| Reloaded word feeds a subtraction supplying the address | 0 | 0 | 256 |

Every counted path reloads a word from the disposable index array. The 864 case supplies an address operand for a multiply-add. The 861 can supply the complete pointer to a load. Its earlier packet provides a descendant pointer, the store bank gathers the selected pointer fields, and a reload delivers them for the next lookup. The producer and the next consumer both matter when costing this representation. The counters cover these particular path lengths on two executions. [Packet address trace](../studies/packet-fma-recurrence.md)

At an 861-cycle horizon the native program has room for **64 more LOADs, 1,627 more STOREs and two more FLOW issues**. A new full-batch address form that adds two FLOW issues per eight-item group therefore needs to free 62 FLOW issues elsewhere. A scratch or memory table that supplies 256 items with one new scalar LOAD each exceeds the LOAD budget by 192. The public STORE counts suggest testing alternatives that use existing wide loads to deliver both a payload and an address ingredient. Their full programs also overwrite protected memory. A native implementation must price legal placement and restoration, including every extra trip to memory. [Public 864 frame effects](public-864-frozen-frame.md) · [Public 861 frame effects](public-861-frozen-frame.md)

The native instruction digest is `98fd3b71b24a49beb43809840dd21fd42f6946bfbe6cfcd9fafad7b792877c7c`. To reproduce, decompress the native kernel JSON from the linked 880 archive, fetch the pinned public tapes using the provenance guide, and run the command below. JSON includes per-seed issue totals, signed capacity remaining at the target and `stored_address_inputs` grouped by opcode and memory region.

```sh
python -m scripts.lane_role_attribution "$NATIVE_880" \
  artifacts/public-kernels/864.kernel.json artifacts/public-kernels/861.kernel.json \
  --seeds 123 9241 --target-cycles 861
```

## Earlier 890 comparison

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

## Repricing the merged 884 kernel

The pinned [884 compiler plan](../studies/stage1-graded-884-plan.json) issues 52,674 arithmetic lanes. A cycle supplies 60. Even with perfect packing, the emitted work must fall by **1,014 lanes for 861 cycles** or **1,134 for 859**. The public 861 execution issues 51,499 lanes and leaves 161 unused on both sampled inputs. The native 884 execution leaves 366 unused. These counts measure issued scalar lanes, with each vector arithmetic issue contributing eight.

| First round reached by the address calculation | Native 884 arithmetic lanes | Public 861 arithmetic lanes | Difference |
| --- | ---: | ---: | ---: |
| 3 | 272 | 256 | 16 |
| 5 | 448 | 256 | 192 |
| 7 | 512 | 0 | 512 |
| 9 | 512 | 256 | 256 |
| 10 | 256 | 256 | 0 |
| 14 | 256 | 224 | 32 |
| **All index/address arithmetic** | **2,256** | **1,248** | **1,008** |

The tracer obtained the same address counts on frozen seeds 123 and 9241. Both kernels execute 40,960 primary hash lanes, 768 hash-constant repairs and 4,096 node XORs. Native broadcasts cost 256 lanes and public broadcasts cost 48. The public tape has a different memory contract and uses indirect dispatch. Its address counts give a target for compiler design.

### When a rewrite can claim shared setup

For each whole address instruction on the straight-line native tape, the [ownership tool](../../scripts/research/address_setup_ownership.py) traces scratch read-after-write edges backwards. It follows both data arms and the condition of every select. It credits a constant, broadcast, scalar or vector setup operation, or FLOW operation only when every immediate reader is already owned by the selected address instructions. It keeps memory accesses other than literal loads as boundaries. The tool emits the exact address slots that must be replaced before each original setup can retire. A replacement that still consumes any old input must charge that input again. The slot lists matched exactly across both seeds.

| Original address operations replaced | Address FMAs | Associated scalar setup | Associated vector setup | FLOW | Literal LOAD |
| --- | ---: | ---: | ---: | ---: | ---: |
| Round 5 | 56 | 5 | 4 | 48 | 2 |
| Round 7 | 64 | 3 | 2 | 32 | 0 |
| Round 9 | 64 | 5 | 4 | 32 | 4 |
| All three | 184 | 13 | 11 | 115 | 7 |

The three rounds share setup. For example, one broadcast feeds 64 address FMAs across rounds 5 and 7. Replacing either round alone leaves readers in the other. All 11 vector setups in the joint row are broadcasts.

CP-SAT priced the maximum existing arithmetic setup that could retire when replacing up to a given number of the 184 FMAs. For this objective, issues reaching exactly the same priced setups can be grouped. Taking part of a group earns zero additional credit, and the budget is an upper limit. The 128 issues reaching a priced setup form just five groups of 8, 24, 32, 32 and 32. The other 56 earn no arithmetic setup credit. Each selected group pays its full issue count. A setup earns its weight only if all its groups are selected. Enumerating all 32 combinations independently reproduced the CP-SAT optima.

| Maximum original address issues replaced | 7 | 8 | 16 | 31 | 32 | 48 | 64 | 96 | 128 | 184 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Maximum removable arithmetic setup lanes | 0 | 18 | 18 | 18 | 37 | 47 | 66 | 93 | 101 | 101 |

Each solve proved optimal within 0.000038 deterministic units, with one worker, seed 1 and a one-unit budget. The eight-issue choice in round 5 feeds from two private broadcasts and two scalar subtracts. This explains the measured [885 to 884 change](../studies/connected-three-word-packets.md). Eight fewer address FMAs remove 64 lanes, and their new private setup adds 18, for a net saving of 46.

**Implication for a joint lowering.** If it matched the public address counts in rounds 5, 7 and 9, retired all 101 eligible setup lanes, and needed no new arithmetic setup, the native workload would be 51,613 lanes. That leaves just 47 idle lanes at 861 cycles. It exceeds the entire 860-cycle capacity by 13 lanes and the 859-cycle capacity by 73. A full compiler candidate must also price its replacement FLOW and LOAD instructions, preserve the native frame, and produce a legal schedule.

Reproduce with the graded 884 kernel emitted by the plan and the pinned public 861 tape. The native kernel file SHA-256 is `5d9b6e2024e9709d41ba3da023974bf81dad6bacbaf9121f34feff1fe542d8ef`. The pricing run used OR-Tools 9.15.6755.

```sh
python -m scripts.lane_role_attribution "$NATIVE_884" "$PUBLIC_861" --seeds 123 9241 --markdown
python -m scripts.research.address_setup_ownership "$NATIVE_884" --issues
python -m scripts.research.address_setup_ownership "$NATIVE_884" --rounds 5 7 9 \
  --limits 0 7 8 16 31 32 48 64 96 128 184 --dtime 1
```
