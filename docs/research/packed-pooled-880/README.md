# An 880-cycle packed physical tape

Joint issue compaction and scratch allocation reduced the early-header packed tape from 881 to **880 cycles** at height 10, batch 256 and 16 rounds. The source is the literal-port result with ordered instruction SHA-256 `490003c5b9a06c36f0c9ca9dd3e2f152fe778cf93a695a5a2d46b060c8eb40fb`. [Source study](../literal-ports-881.md)

The constructor alternates backward and forward issue scheduling. It retains true scratch dataflow and memory edges from both header layouts, and preserves the version order required inside tied contiguous operands. It grants synchronous VALU-to-ALU re-encoding before allocating scratch. The selected calendar shifts one binary vector issue, fits in 983 live scratch words at peak, and preserves the reaching instruction and lane for all 146,023 scratch-word reads. [Reallocation method](../stored-d9-schedule-comparison.md)

| Tape | Cycles | VALU | ALU | LOAD | FLOW | STORE | Arithmetic lanes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Source | 881 | 5,266 | 10,494 | 1,658 | 859 | 95 | 52,622 |
| Reallocated | **880** | 5,265 | 10,502 | 1,658 | 859 | 95 | 52,622 |

The symbolic checker proved equality with the source in the complete written-address set and the final value at every written word for both header layouts. The output and protected memory frame passed 64 sampled inputs per layout. The executable also passed all strict vendored upstream tests. The issue counts above are identical under both layouts.

The result digest in bundle insertion order is `98fd3b71b24a49beb43809840dd21fd42f6946bfbe6cfcd9fafad7b792877c7c`. Sorting the object keys inside each bundle gives `614604e6108e5e67cb197cf30daa692ca0a74b23e9321fbfe7ce5969cfcc85e5`. Physical operation IDs and the memory receipt use insertion order.

The matched fixed-engine constructor retained 881 on this source. The paired striped control retained 883 with either resource model. Applying pooled reallocation a second time to the 880 tape, with the same memory order transported through its physical operation identities, retained 880.

## Fixed-graph bound

The [879-cycle certificate](target-879.json) allows unrestricted issue clocks throughout the shorter horizon and synchronous scalar encodings of eligible binary vector issues. It keeps the emitted scratch layout and the conservative physical dependencies under both headers. It requires 52,534 priced units against 52,512 available. The executable witness and certificate establish 880 as the optimum for that fixed graph and encoding family.

A separate certificate still requires 52,517 priced units against 52,512 available when scratch words may be reassigned, memory ordering is dropped and eligible vector lanes may issue independently. It retains the selected instruction stream's reaching scratch producers. [Scratch-dataflow proof](https://github.com/jmalicki/anthropic-perf-eval/pull/508)

## Reproduction

The [memory edges](memory.json.gz) and [calendar](clocks.json.gz) index the ordered physical operations in the [source](source.json.gz). The [executable](kernel.json.gz) contains the resulting re-encoded operations and scratch assignments. The [receipt](receipt.json) records the clock, scratch, symbolic and sampled checks. The constructor uses deterministic list scheduling and first-fit scratch allocation. When the instructions change, the report records any input postpass receipt as parent provenance.

```sh
dir=docs/research/packed-pooled-880
run=$(mktemp -d)
uv run --locked python -m scripts.research.pooled_physical_record \
  "$dir/source.json.gz" "$dir/memory.json.gz" "$run/replay" --audit-memory
gzip -dc "$dir/kernel.json.gz" | cmp - "$run/replay/kernel.json"
gzip -dc "$dir/clocks.json.gz" | cmp - "$run/replay/clocks.json"
uv run --locked sh scripts/check_upstream.sh --strict --kernel "$run/replay/kernel.json"
uv run --locked python -m scripts.research.retiming_price_certificate \
  "$run/replay/kernel.json" "$dir/target-879.json"
```

## Without the memory archive, from the header-scalar tape

`--lift-memory` derives the memory edges by lifting the source on both header layouts, the same lift that `--audit-memory` compares the archive with, so the [memory edges](memory.json.gz) are not needed: on the source above it emits the same kernel. Pooled reallocation also reaches 880 two steps earlier in the chain. From the header-scalar tape c6 (instruction digest `91a10e39…`, the output of the sixth post-scheduling step in `tests/test_880_pin.py`) it gives **880** cycles, ordered digest `62c3676c5b1e1196c101c469e5cd16eb9790c2ece1ed074169609d6d02d5761f`, with two synchronous VALU-to-ALU shifts and 975 peak live words. That kernel passes the strict vendored upstream suite and the frame-preserving memory contract on both layouts. So the early lane-packing replay and the literal-port step are not needed for 880. Pooled reallocation from the lane-packed tape c7 stays at 881.

| Pooled reallocation input | Window lanes | Excess one cycle shorter | Result |
| --- | ---: | ---: | ---: |
| Native 883 | 52,591 | −29 | 883 |
| Cold-retimed 881 and the first five steps (c1 to c5) | 52,528 to 52,498 | +28 to −2 | 881 |
| c6 header scalar | 52,494 | −6 | **880** |
| c7 lane packing | 52,492 | −8 | 881 |
| c8 literal ports (the source above) | 52,492 | −8 | **880** |

Dropping any one of the first six steps leaves 881 (excess −4 to +13). `scripts/research/window_lanes.py` prints these counts for any tape, and `--lift-memory` adds them to the receipt. They count the arithmetic lanes issued in ticks [3, rows − 2) at the tape's own clocks, against the capacity of that window one cycle shorter (the arithmetic window of the [880 price certificate](../881-constant-issue/target-880.json)). This is an empirical indicator, not a bound: retiming can move work into the head and tail, and both the native 883 and c7 have negative excess yet keep their length.

```sh
run=$(mktemp -d)
uv run --locked python -m scripts.research.pooled_physical_record C6_TAPE "$run/c6" --lift-memory
uv run --locked python -m scripts.research.window_lanes C6_TAPE "$run/c6/kernel.json"
```

## Without hand-picked arguments

`scripts/research/priced_chain.py` starts from the archived cold-retimed 881 tape. It automates the downstream choices only. Fresh recovery from the native 883 plan is a separate test.

1. **Prices.** The bucket LP of `discover_retiming_prices` finds an integer price certificate for 880 cycles. The independent checker must report `capacity_infeasible`: the input's fixed graph cannot run in 880, deficit 19. Otherwise the chain stops. On the 881 tape the discovered prices are the archived `target-880.json` without its weight-1 FLOW [2, 4) and LOAD [2, 5) rows, and steps 1 to 3 give the recorded c1 to c3 byte for byte.
2. **Covers and select recovery, coupled.** The header-vector step keeps its own objective: retire the most issues, then use the fewest new ones. When no inverse-affine package then fits, a package that saves lanes and fits the exact FLOW calendar, but overflows fixed-tick rows of non-FLOW engines (ALU, VALU, LOAD or STORE), becomes a requirement on the covers. At each such row the covers must retire the issues they already retire there plus the excess, since the excess is measured on the covers' own tape. A row's requirement only grows. If no attempt recovers a select, the chain keeps the first attempt's covers, chosen with no requirement. It records the failure before attempting later diagnostic stages. The report says `recovered: false` and `status: recovery_failed`, and the command exits 1. On c3 the one such package needs an ALU slot at tick 15, its FLOW peer becoming `+ 4, 30, 1528` there. Under that requirement the covers retire exactly the four issues `--prefer flow 9 10 --prefer alu 15 16` chose, and c4 and c5 equal the recorded tapes.
3. **Header scalar and pooled reallocation.** The header-scalar step runs with its default objective, giving c6 `e9a78488…`. Pooled reallocation with lifted memory then gives **880** cycles, ordered digest `160dbcb0ca3b7326d31bf3b7e7df82a9c1cc9e38e0ac9f351ca91885c4ac5ec8`. That kernel passes the strict vendored suite and the frame-preserving contract on both layouts.

`--prefer flow 9 10` is not needed for select recovery: requiring only the ALU slot lets the recovery succeed. But step 4 run as `header_vector_materialization --prefer alu 15 16` retires just that one issue. That run counts only retirements inside the preferred window, then uses as few new issues as possible, and pooled reallocation then stays at 881 at the same window count (52,494). The extra retired issues the default objective adds matter to the list scheduler, not to the certificate. From c3 on, every tape's priced work at 880 is within capacity, so the certificate no longer separates them.

`tests/test_880_pin.py::test_priced_chain_without_hand_arguments` (deep tier) pins the run. The report records the input and stage digests, each cover attempt, CP-SAT objectives, local bounds and consumed deterministic units. GLOP exposes iterations and its configured deterministic budget through this interface, without a consumed deterministic time. A failed symbolic check stops the chain even when testing a candidate cut.

The 879 certificate above covers the original packed graph. Applying it to a different output requires checking that graph separately.

```sh
uv run python -m scripts.research.priced_chain docs/research/881-constant-issue/native-cold-881.json.gz --out-dir "$(mktemp -d)/chain"
```
