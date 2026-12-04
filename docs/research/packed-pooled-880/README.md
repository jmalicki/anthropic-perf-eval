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
