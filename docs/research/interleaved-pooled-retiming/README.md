# Joint clock placement and scratch allocation for interleaved packets

Joint placement reduces the [932-cycle rebound tape](../interleaved-scratch-rebinding/README.md) to **885 cycles**. The ordinary tape remains **883 cycles** under the same deterministic policy. The [16-group two-anchor variant](https://github.com/jmalicki/anthropic-perf-eval/pull/695) has less arithmetic work and reaches **887 cycles** in the matched run.

| Source | Input cycles | Stock #506 | Ordinal-only | Peak live words, ordinal | Word reads verified | Memory rows |
|---|---:|---:|---:|---:|---:|---:|
| Ordinary | 883 | 883 | 883 | 1,021 | 146,316 | 25,919 |
| Interleaved joint R9 | 1,724 | 888 | 887 | 1,236 | 144,952 | 42,441 |
| Same joint program, rebound | 932 | 885 | 885 | 1,248 | 144,952 | 42,441 |
| Two-anchor dual16 | 1,855 | 887 | 887 | 1,388 | 145,300 | 44,662 |

The [stock pooled compiler](../packed-pooled-880/README.md) schedules the scratch value-dependence graph and binds each proposed calendar to scratch. It retains the original within-component order wherever contiguous operands make that order unavoidable. The ordinal run uses the same scheduler and allocator, seeds the proposals with a source operation's ordinal only, and performs the subsequent forward and backward passes on the generated calendars. Both policies can lower an eligible binary VALU to eight synchronous ALU lane issues. The ordinal variant evaluates the same portfolio on each source and retains the first physically verified allocation in makespan and peak-live order. It uses neither input dates nor coordinate-specific recipes as scheduling priorities. Input dates still identify the reaching values and the original LOAD and STORE relationships.

The adapter verifies the original memory footprints independently for the two header layouts and passes the exact [compact ordered STORE frontier](https://github.com/jmalicki/anthropic-perf-eval/tree/6e3c32eb62e0bec1e9844421458bdad205d4aceb) to the pooled allocator. It proves equality of the scheduling graph to that frontier plus scratch dependencies. Each result checks every original scratch read at its new binding and proves symbolic equality to its own physical source for all written memory addresses and values on both ABIs. Four seeds per ABI also check the whole protected frame and reference output. There was no CP-SAT solve.

The three optional VALU shifts in the 887-cycle raw interleaved result change the counts to 10,488 ALU and 5,219 VALU. The 885-cycle ordinal rebound keeps the original 10,464 ALU and 5,222 VALU. Both spend 52,240 pooled arithmetic lanes, with 1,698 LOAD, 394 STORE and 848 FLOW. The dual16 ordinal result spends 52,120 lanes, with 1,715 LOAD, 541 STORE and 860 FLOW. Its 120 fewer arithmetic lanes did not yield fewer cycles than the best rebound schedule. At 860 cycles these two representations still exceed pooled arithmetic capacity by 640 and 520 lanes, respectively. The compilers used here only convert eligible VALU issues to ALU, so each representation also retains at least 10,464 ALU issues, a separate 872-cycle capacity floor. The earlier 880-cycle lower bound applies to the specific fixed scratch assignment in the rebound study.

## Reproduce

Use the project Python environment and an `ALIAS_CHECKOUT` at the pinned commit linked above. `OUT` must name an existing directory with fresh child output paths.

```sh
export PYTHONPATH=".:docs/research/scatter-alias-retiming:$ALIAS_CHECKOUT/docs/research/ssa-gather-fields"
study=docs/research/interleaved-pooled-retiming
python "$study/compare.py" docs/research/target860-resource/native.kernel.json.gz \
  4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b "$OUT/ordinary"
python "$study/compare.py" docs/research/interleaved-fixed-retiming/tape.json.gz \
  90e4f435e8d74d5f51360a2e0e0227317daf93acd5a12ab4eb931c5e258841ce "$OUT/joint"
python "$study/compare.py" docs/research/interleaved-scratch-rebinding/schedule.json.gz \
  a2c3a80bbf28b93acea05e8615b0b8cfd3697804bce5fb2e9f9e3c883fd87107 "$OUT/rebound"
```

Use `--policy stock` for the original #506 proposal policy. The dual16 source is the `raw` arm of `five_fields.py` at [#695 revision 06838cae](https://github.com/jmalicki/anthropic-perf-eval/tree/06838cae488a3692b28ae2427231e55bd7548f7e). Build it through `full.build` with `slim=native_d5_five_fields`, `aligned=True`, `stream_anchor=True`, `interleaved=True`, `d9_groups=range(32)`, `two_anchor_groups=ARMS["dual16"][0]` and `dual_reload=True`. Write the tape with that study's `replay.wire`. Its pinned digest is `864cb9aef6c4bd13bb65d361e16e1a6c823bba0a44b027686fc81b2add8c3c0f`.

[Matched receipts](receipts.json)

| Ordinal witness | Emitted instructions | Source-indexed clocks |
|---|---|---|
| Ordinary | [883 cycles](ordinary-883.json.gz) | [Clocks](ordinary-clocks.json.gz) |
| Interleaved joint R9 | [887 cycles](joint-887.json.gz) | [Clocks](joint-clocks.json.gz) |
| Rebound | [885 cycles](rebound-885.json.gz) | [Clocks](rebound-clocks.json.gz) |
| Dual16 | [887 cycles](dual16-887.json.gz) | [Clocks](dual16-clocks.json.gz) |
