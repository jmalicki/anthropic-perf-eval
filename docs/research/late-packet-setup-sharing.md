# Sharing native packet setup after address activation

The `late-pure-cse` compiler transform reuses equal SSA expressions after the memory passes have installed the deferred packet addresses. The earlier `pure-cse` pass runs while the original address remains live for lease and footprint analysis. The late pass uses the same typed value numbering and dominance checks, with the actual packet address expressions now visible.

In the pinned 884 plan, the D3→D5 and D5→D7 stride-three record transitions both use the bias vectors `33 − 3I` and `27 − 3I`, where `I` is the indices pointer loaded from the header. Each vector is identical on either header layout under 32-bit modular arithmetic. Sharing both complete expressions reuses one multiply, two subtracts and two broadcasts. The two additional bias arms at D5 still serve their existing consumers. The packet tables and memory instructions retain their original semantics.

| Full native build | Cycles | ALU | VALU | Arithmetic lanes | LOAD | STORE | FLOW | Peak scratch words |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Published 884 pin | 884 | 10,474 | 5,275 | 52,674 | 1,656 | 95 | 860 | 1,235 |
| With late pure CSE | 884 | 10,431 | 5,278 | 52,655 | 1,656 | 95 | 860 | 1,216 |

The native SSA removes three ALU and two VALU setup instructions. The scheduled tape saves 19 arithmetic-equivalent lanes and 19 peak scratch words at the same 884 cycles. Its instruction-list SHA-256 is `ad4e2161b2a8d5bcfb9ec754ea5dae370cd82422ab3fcef24265abd02b44aebc`. The pin requires the same 884 cycles and tape hash, symbolic dataflow proof, frozen and local layout replay, frozen strict grading, and the frozen memory frame.

## Reproduce

The regression uses the [published 884 plan](../studies/stage1-graded-884-plan.json) with `late-pure-cse` appended to the transform list and all other plan options fixed.

```sh
uv run python scripts/build_slot.py run --slot any-build --who late-cse --purpose 884-setup-pin --minutes 5 -- \
  sh -c 'sh scripts/build_scheduler_rs.sh --release && uv run python scripts/test_slot.py late-cse -- uv run pytest -o addopts= tests/test_891_incumbent_pin.py -k late_pure_cse'
```
