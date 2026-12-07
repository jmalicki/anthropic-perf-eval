# Ordered scratch allocation for a scoped tail window

The existing shadow allocator joins a scratch version’s lifetimes into a single interval covering both calendars. The ordered allocator checks each calendar separately and requires a shared physical word to hold versions in the same order in both. Reads occupy the first half of a tick and writes the second. Straight-line scratch versions with contiguous operands move as a component. Components without a conflicting original reuse stay at their original address.

The optional `shadow_scratch --clocks FILE` accepts a JSON array of alternate issue ticks in source bundle order. It emits the original issue calendar with the checked new scratch operands and records the source and result digests. The existing certificate mode retains its original allocator. The verifier checks every source-calendar reaching read, re-lifts the emitted tape under both benchmark headers, and checks alternate-clock precedence and reaching reads. The alternate calendar can exceed issue capacity, since a separate scheduling step must turn it into an executable calendar.

`release_window` selects one or two late targets from operations whose interval can expand when relocatable scratch WAR and WAW edges are relaxed. It keeps scratch RAW edges, memory edges from both headers, and reuse forced inside a contiguous component while proposing clocks. The allocator then attempts to realize those clocks with actual changed scratch operands. The pass is a bounded candidate search. Its failure says nothing about other allocations.

## Full-size native result

The measured input is the h10/b256/r16 881-cycle early-header lane-packed tape. Its bundle-order instruction SHA-256 is `dbb19d418e9c48e12b6397844bbc703a595187b55f8cf63711cb07d9cdf7fee3`. The recolored SHA-256 is `cf984ff508db1b4a59edc8b04289619d066de967ef49679cee535094f8cd4a00`.

Ten components participated in 13 conflicting word reuses. The ordered allocator moved five components, compared with 14 moves from the existing hull allocator on the same alternate clocks. The ordered result preserves 18,365 original issues and checks 146,023 reaching scratch reads. The two actual lifts agree on all 25,919 memory edges. Frozen upstream correctness and all strict speed thresholds pass at 881 cycles. Protected-frame runs at seeds 123 and 9241 also pass on the seven- and eight-word headers.

The alternate clock vector moves three issues relative to the seed. It delays scalars 18146 and 18163 to tick 878 and their common store 18188 to tick 879. The vector is precedence-feasible after recoloring. Its projected weighted overflow is 72, compared with 64 on the original seed. The late moves target a lower-bound obstruction.

Both controls freeze issue ticks below the same anchor, use the same per-issue radius around the seed, and impose the same saved issue cutoffs. There are 60 pooled arithmetic lanes per tick. The mandatory lane counts and exact projected cumulative solver outcomes are as follows.

| Prefix frozen before | Radius | Forced window | Capacity | Original issue graph | Recolored issue graph |
| --- | ---: | --- | ---: | --- | --- |
| 832 | 8 | [832, 878) | 2,760 | 2,762 lanes, infeasible at 0 dtime | 2,760 lanes, INFEASIBLE at 0.00000168 dtime |
| 806 | 24 | [806, 878) | 4,320 | 4,322 lanes, infeasible at 0 dtime | 4,320 lanes, UNKNOWN at 3.98784 dtime |
| 780 | 40 | [780, 878) | 5,880 | 5,882 lanes, infeasible at 0 dtime | 5,880 lanes, UNKNOWN at 3.17013 dtime |

The new physical allocation clears the specific two-lane deficit in all three scopes. The narrow 832 scope also remains infeasible on the required-edge relaxation. The wider solver runs ended at their deterministic budget. The measured executable remains 881 cycles.

## Reproduction

Supply the exact lane-packed input tape above. The early-header lane-packing pass rebuilds it from the mixed-scalar source. The archived seed is in original bundle order, and the saved cutoffs are explicit restrictions for this comparison. The driver checks both instruction digests and both protected frames. [Lane-packing source and replay](https://github.com/jmalicki/anthropic-perf-eval/pull/469)

```bash
PYTHONPATH=. uv run python scripts/build_slot.py run --slot S \
    --who ordered-scratch-tail --purpose 'paired allocation and matched H880 controls' \
    --minutes 8 -- uv run python docs/research/ordered-scratch-tail/reproduce.py \
    early-header-packed.kernel.json ordered-scratch.kernel.json --solve
uv run python scripts/build_slot.py run --slot any-build \
    --who ordered-scratch-frozen --purpose 'strict frozen 881 validation' \
    --minutes 2 -- scripts/check_upstream.sh --strict --kernel ordered-scratch.kernel.json
```
