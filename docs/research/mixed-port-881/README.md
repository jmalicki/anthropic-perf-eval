# Materializing arithmetic results on LOAD and FLOW

The paired-header compiler found four scalar arithmetic results that can be produced on other issue engines in the 881-cycle warm-clock tape. It places each result in its existing scratch word. Three use `add_imm` on FLOW and one uses `const` on LOAD. The whole tape still passes strict frozen grading at 881. [Full input provenance](https://github.com/jmalicki/anthropic-perf-eval/pull/448)

The solver compares word-affine expressions at physically available FLOW slots. It treats nonlinear terms as opaque atoms. A source register and target can differ by an immediate if their coefficients agree independently on each header and the same modular difference applies on both. A literal LOAD needs the same known constant on both headers. A vector producer may also be replaced, but every output lane needs a legal instruction. This permits lane-specific expressions and issue times.

For each candidate word, the replacement must issue after the preceding write, after or in the final read of the preceding value, before the next write, and before the original value's first reader. CP-SAT preserves write order when adjacent producers are both removed. New scratch reads must still observe their original producer even when another replacement moves the preceding or following write. Existing arithmetic is kept whenever the solver declines its replacement. Each FLOW offer uses the first available matching scratch representative. The model charges every new LOAD and FLOW at its selected clock, maximizes savings at the supplied integer prices, then maximizes raw arithmetic lanes saved. The emitted tape must preserve final memory and the complete written footprint under both headers.

## Full-size result

The scan covers all original arithmetic producers and physically free LOAD/FLOW slots. It admitted 130 producer packages. At the archived 880 prices, the fixed-calendar selection reached optimality: four arithmetic lanes removed in 0.003357 deterministic units. The table shows separate full-graph minimum-price checks. Each row is strictly graded 881.

| Full physical graph | ALU | VALU | LOAD | FLOW | STORE | Minimum priced work at 880 |
|---|---:|---:|---:|---:|---:|---:|
| Warm input | 10,505 | 5,266 | 1,651 | 856 | 95 | 52,583 |
| Replaced arithmetic | 10,501 | 5,266 | 1,652 | 859 | 95 | 52,579 |
| Early uniform synthesis added | 10,502 | 5,266 | 1,652 | 859 | 95 | 52,571 |

The optional early synthesis stage examines later uniform vector results. It looks for a scalar binary expression in a free ALU slot before the first priced arithmetic window, followed by a broadcast in the next free vector slot. It uses an original destination bank whose earlier value has no remaining reader. Here, an eight-lane multiply at tick 6 produces the constant 9. A scalar subtraction at tick 1 computes it from 10 and 1. A broadcast at tick 2 writes all eight result words. The transform adds one unpriced scalar issue.

The original 880 certificate has capacity 52,572. It proves deficits of 11 and 7 on the first two rows. It is inconclusive on the third graph, whose minimum is one unit below capacity. A cold contraction search on the third graph consumed 65.000020 deterministic units across 118 windows without a shorter witness. The compact instruction hashes for the three rows are `a7c4d095e843e93476879451eab80ddef3f61ac51f533675aea724a5e299f4a2`, `e8f60149e8d207ae966ce9b49e466f6a28e3769df8c9b7f0f7a3b21d3a2bf21b`, and `c8715c1bf048ec89e85296c2c93f84dcd6f4381621e5ee4e859591afa6e6d130`.

## Replay

Supply the warm input tape and new output paths. Omit `--early-uniform` to reproduce the second row. The price command returns exit status 1 when the checked functional is inconclusive.

```sh
price=docs/research/881-constant-issue/target-880.json
uv run python scripts/build_slot.py run --slot S --who priced-ports \
  --purpose "select mixed-port arithmetic and prove output" --minutes 2 -- \
  uv run python -m scripts.research.priced_port_materialization "$warm_input" "$price" \
  --early-uniform --out /tmp/early-port-881.json
sh scripts/check_upstream.sh --strict --kernel /tmp/early-port-881.json
uv run python -m scripts.research.retiming_price_certificate /tmp/early-port-881.json "$price"
```
