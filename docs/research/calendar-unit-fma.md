# Unit-multiplier lowering on a fixed 883 calendar

The [native unit-FMA experiment](https://github.com/jmalicki/anthropic-perf-eval/pull/408) saved work but changed the independently generated greedy schedule. The fixed-calendar version rewrites each proven `(-1) * digit + base` to `base - digit` in the same VALU cycle. A factor of `1` similarly becomes an addition. The scratch analysis commits each bundle's writes after reading its inputs, and requires the same proved coefficient in all eight lanes. This supports literal broadcasts, self-comparison and constant `add_imm` producers. The transform is independent of rounds, physical scratch addresses and packet layout.

A backwards reaching-definition pass keeps every main-memory access and any potentially trapping instruction, then removes safe scratch-only instructions with no live result. It preserves the issue cycles and engines of retained instructions. An empty engine list reserves an issue cycle when every slot in that bundle is removed. Both the rewrite and the proof validate every slot against the frozen ISA before interpreting it. The physical proof independently checks ordered memory accesses and final memory for arbitrary initial memory and scratch, using the exact wrapping-word FMA identities. The command writes a result only after this check passes.

| Source | Baseline lanes | Rewritten lanes | Rewritten ALU / VALU | Rewritten LOAD / FLOW / STORE | Cycles |
|---|---:|---:|---|---|---:|
| Native reserve [#406](https://github.com/jmalicki/anthropic-perf-eval/pull/406) | 52,655 | 52,647 | 10,471 / 5,272 | 1,654 / 861 / 95 | 883 |
| Native address CSE [#410](https://github.com/jmalicki/anthropic-perf-eval/pull/410) | 52,625 | 52,617 | 10,457 / 5,270 | 1,654 / 861 / 95 | 883 |
| Fixed-calendar address sharing | 52,625 | 52,617 | 10,441 / 5,272 | 1,654 / 861 / 95 | 883 |

All three inputs lower 32 live FMAs and remove exactly the shared `-1` constant LOAD and its VALU broadcast. DCE alone removes zero slots. The 38-lane combined saving versus the reserve source consists of 30 lanes from address sharing and eight from the retired broadcast. Each rewritten subtract is eligible for the retimer's synchronous eight-ALU alternative. Across both header layouts, the physical lift finds all 32 new shifts on both combined tapes. The fixed-calendar address-sharing arm retains the 883-cycle FLOW bound. The native address-CSE arm has an 882-cycle FLOW bound from 738 issues plus a 144-cycle tail. A four-cycle guard reallocation using [the guarded allocator](https://github.com/jmalicki/anthropic-perf-eval/pull/409) supplies separate physical graphs for retiming.

| Reallocated four-cycle-guard tape | Physical critical path | FLOW with at least 180 later cycles | Fixed / synchronous-shift window floors | Instruction-list SHA-256 |
|---|---:|---:|---:|---|
| Native address CSE plus unit lowering | 597 | 646 | 880 / 878 | `42703a728c6d74cbf82e4e9d7967bc1534c0759a525b2897151a215b434377ac` |
| Fixed-calendar address sharing plus unit lowering | 578 | 640 | 880 / 879 | `1ecc068a227f3d6e4dc9fc49246b15abfbe5680a77eb84906642d7bac2eb5752` |

Strict frozen grading, the physical equivalence check and enforced protected frames for both headers pass on all three rewritten tapes. The fixed-calendar address-sharing and native address-CSE combinations also pass strict grading and both frames after the guarded scratch reallocation.

| Source | Input instruction-list SHA-256 | Rewritten instruction-list SHA-256 |
|---|---|---|
| Reserve | `4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b` | `3e7d81a797533fdf71152960d156f77750eed54c9bbf23ed4f28a7c4fd54c729` |
| Native address CSE | `2261e748017e846b967e74a3fb980325aeaec93b312baff3809828001f871e01` | `cca4dfc436725b81a8afd546ed26b56e4062a16d4b1dc067b21fc7d2c292df60` |
| Fixed-calendar address sharing | `f23cb9f6f636bd9d3f19a5e67624124f3fa73f45634d727da46ba65c001769e2` | `4e5ee7907cbeabd6328778ab336f5e4b856760b47dcac2535158b336dccf7e55` |

```sh
uv run python scripts/build_slot.py run --slot any-build --who calendar-unit-fma \
    --purpose 'rewrite and prove a fixed 883 calendar' --minutes 2 -- \
    uv run python -m scripts.research.calendar_unit_fma /path/to/source.kernel.json \
    --out /path/to/unit.kernel.json
```

Pass `--dce-only` on the same source to reproduce the matched deletion control. Use the rewritten tape as the input to the physical retiming tools. The combined tapes were measured at 883 cycles, with arithmetic work 957 lanes above 861-cycle raw capacity.
