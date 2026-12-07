# Warm clock transfer across affine scratch placements

The maximum-forward-slack affine 882 tape can run in **881 cycles** after uniform constant preparation, physical operand sharing, and transfer of the *historical 881 issue calendar*. The output passed strict frozen grading and the frozen memory frame. Symbolic replay on both supported headers reproduced complete final memory and the write footprint of the 882 input.

## Seed provenance

This control uses all 18,359 operation times from the existing [881 calendar](calendar.json.gz). Those times belong to the [historical prepared source](prepared-source.json.gz), whose compact instruction digest is `cc8dc2879244abd34b3eeab37f4ecc54f1b495647813ffb3dd3bdae1aeccf924`. The compressed calendar file SHA-256 is `34558ce4cf862fd6d4cd56b59010294971ae5d2e54d2d13dbaf356a3d8446484`. The clock search that generated this historical input is prior work. The only subsequent solve time reported here is the per-tick issue repair.

The target comes from the [maximum-forward-slack 882 compiler output](https://github.com/jmalicki/anthropic-perf-eval/pull/445), followed by the [earlier-uniform constant setup pass](https://github.com/jmalicki/anthropic-perf-eval/pull/447) and physical operand sharing. The earlier uniform-setup preparation is described in [the cold preparation study](https://github.com/jmalicki/anthropic-perf-eval/pull/441). This target uses scratch words 1528–1535 for the affine temporary through its final read. The historical preparation used 1489–1496.

| Stage | Cycles | ALU | VALU | LOAD | FLOW | STORE | Compact instruction SHA-256 |
|---|---:|---:|---:|---:|---:|---:|---|
| Maximum-slack affine output | 882 | 10,489 | 5,268 | 1,654 | 860 | 95 | `b6fad912a6017464c66f60380bcd7dad10289426067395ace6cd6627de3bb2d2` |
| Prepared maximum-slack source | 882 | 10,488 | 5,268 | 1,652 | 856 | 95 | `8bd136cb48e96fe5d0712a2455fe705401a9ef68f746e2496a406911197c0420` |
| Transferred clock and issue repair | **881** | 10,505 | 5,266 | 1,651 | 856 | 95 | `a7c4d095e843e93476879451eab80ddef3f61ac51f533675aea724a5e299f4a2` |

## Checked transfer

The encoder authenticates the calendar’s ordered instruction digest against its donor source and requires the same complete benchmark shape. It aligns operations by original tick, engine, and ordinal within the engine. It checks opcode, immediates, write width and every operand's reaching producer and lane, allowing scratch addresses to change. Engine-key order inside a JSON bundle may differ. The 145,994 source operand versions matched.

New scratch aliases can introduce hazards even when the original programs have identical reads. The encoder separately lifts the target under both header layouts and checks the transferred clocks against all of its physical dependencies. The historical source had 133,548 scratch edges, and the target has 133,547. Neither graph has a scratch violation at these clocks. The encoder then reconstructs valid literal/ALU/VALU/FLOW choices at every target tick. It changed four encodings in 0.00001629 deterministic units: two at tick 1 and one vector issue each at ticks 7 and 14.

## Fixed-graph lower bound

The [historical 880 integer price functional](target-880.json) also verifies on this new emitted graph. A fresh full lift gives 52,583 minimum priced work against 52,572 capacity, a deficit of 11. The proof checks 18,373 operations, 144 varying thresholds, 237 projected implications, and a maximum flow of 167. Together with the warm witness this establishes the graph’s 881-cycle optimum under arbitrary retiming and the checked synchronous vector-to-scalar shift encoding.

## Replay

Use the repository build-slot workflow for the solver invocation. The output path must be new. Supply the expanded compiler-generated target tape as `prepared` and the preceding maximum-slack 882 as `reference`.

```sh
study=docs/research/881-constant-issue
uv run python scripts/build_slot.py run --slot S --who warm-clock \
  --purpose "verify source versions and recover the historical issue calendar" --minutes 4 -- \
  uv run python -m scripts.research.constant_issue_repair "$prepared" "$study/calendar.json.gz" \
  --calendar-parent "$study/prepared-source.json.gz" --reference "$reference" --out /tmp/warm-881.json
sh scripts/check_upstream.sh --strict --kernel /tmp/warm-881.json
uv run python -m scripts.research.retiming_price_certificate /tmp/warm-881.json "$study/target-880.json"
```
