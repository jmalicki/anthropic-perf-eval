# Fuse the packet lane packs with their consumer XOR

The selective-CSE 950-cycle plan assembles both arms of each packet-child select with eight scalar adds against zero. The finished SSA pass `pack-xor` recognizes these ordered lane packs and a vector XOR that is the select's only reader. Each lane of the original incoming state XORs with the original producer word in both arms. The existing select takes the two new packs and defines the old XOR destination. The pass retains the select's legal flow and multiply-add alternatives. Surgery checks dependencies and liveness before the rewritten graph reaches scheduling. The rewrite uses the same packet reads and increases the lifetime of some original packet lanes.

The selector is an optional list of counts by consumer round. Each count takes the first that many eligible sites in the emitted SSA order. Omitted rounds take zero sites when a list is present. With no list, the pass rewrites all eligible sites. Round metadata controls experiment selection. Operand definitions, lane maps and use counts establish eligibility. The option can be supplied in the plan's top-level `pack_xor_prefix` field or in `build_options` and is preserved by stage 1 replay. Refinement drops the pinned prefix when moving to a different SSA graph.

## Full-size greedy comparison

All rows use the same selective-CSE plan and pinned greedy policy. The study rebuilt and simulated the 10-height, 16-round, 256-lane kernel for every point.

| Consumer rounds and prefix counts | Applied sites | Arithmetic equivalents | Peak live words | Simulator cycles |
| --- | ---: | ---: | ---: | ---: |
| Control | 0 | 7,054.875 | 1,361 | 950 |
| 6 × 16 | 16 | 7,038.875 | 1,369 | 949 |
| 15 × 16 | 16 | 7,038.875 | 1,353 | 949 |
| 6 × 16 and 15 × 16 | 32 | 7,022.875 | 1,385 | 947 |
| 6 × 32 | 32 | 7,022.875 | 1,393 | 946 |
| 15 × 32 | 32 | 7,022.875 | 1,345 | 946 |
| 6 × 32 and 15 × 32 | 64 | 6,990.875 | 1,457 | 942 |
| Every site, including two in round 4 | 66 | 6,988.875 | 1,417 | 942 |

Every point issued 1,791 loads, 47 stores and 728 scheduled flow slots, excluding the two harness pauses. The all-sites graph replaced 1,056 scalar adds with 1,056 scalar XORs and removed 66 vector XORs. The reduction in issued arithmetic was 66 vector equivalents, with eight fewer simulator cycles. The all-sites point tied the two-window point and used 40 fewer peak live words. Both the control and the all-sites point passed the strict frozen harness. The temporal SSA checker proved equality of all 256 values and the memory frame outside the index scratch region in both the frozen seven-word and local eight-word layouts. The experiment used greedy rescheduling throughout.

## Reproduction

Copy [the 950-cycle plan](stage1-cse-950-plan.json). Append `"pack-xor"` after `"pure-cse"` in both `transform` lists. Keep the selective CSE mask, signature, packet coverage and greedy settings. Set `pack_xor_prefix` at the top level and in `build_options` to `[0,0,0,0,32,0,32,0,0,0,0,0,0,0,0,32]` for the measured all-sites point. Use zero for an omitted comparison round, and 16 or 32 for a half or full prefix in round 6 or 15. The ordinary stage 1 replay reproduced the all-sites point.

```sh
uv run python -m scripts.emission_structure refine --budget 0 \
  --seed-plan "$BEST_PLAN" --out "$REPLAY_PLAN" --save-kernel "$REPLAY_KERNEL"
sh scripts/check_upstream.sh --strict --kernel "$REPLAY_KERNEL"
uv run python -m verification.ssa_equivalence "$CONTROL_SSA" "$CANDIDATE_SSA" \
  --temporal-memory --values-only
```

Export the two scheduler JSONs with `build_kernel_with_args(**plan["build_options"], emission_plan=path, output_json=...)` using the corresponding plan in each build.
