# Issue common D7 addresses independently during startup

The ten-group source already gives 64 D5 field definitions their D7 VSTORE address consumers. A second SSA reuse rule would find the same versions and could not remove another definition. The public 864 and 865 take the same general approach in their own layouts, with 32 D5 pointer fields serving as actual staging VSTORE bases. Moving the address production to the first idle FLOW slots is a separate option once the common slab makes each address an ABI-independent constant. This shortens the balanced [shared staging and sparse splat calendar](sparse-splats.md) from 902 to **897 cycles** at identical issue counts. [Native address closure](https://github.com/jmalicki/anthropic-perf-eval/pull/771) · [Public pointer trace](https://github.com/jmalicki/anthropic-perf-eval/pull/781)

| Executable startup | Cycles | ALU | VALU | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Relative FLOW and late literals | 902 | 10,512 | 5,185 | 1,720 | 860 | 621 |
| Three literals moved earlier | 899 | 10,512 | 5,185 | 1,720 | 860 | 621 |
| Also define three addresses independently | 897 | 10,512 | 5,185 | 1,720 | 860 | 621 |
| Also move two setup vectors earlier | 897 | 10,512 | 5,185 | 1,720 | 860 | 621 |

The reduced comparison covers six scalar definitions while holding the other original instructions in their calendar order. The existing LOAD literals for offsets 504, 496 and 488 move to ticks 5, 6 and 12. The three original relative FLOW definitions for offsets 8, 16 and 32 depend on the common base written at source tick 24. The matching absolute definitions use the same three FLOW issues and can run at ticks 0, 1 and 3. Each uses `add_imm` with a provably untouched initial-zero input. Each destination is a first write to its physical word, with no preceding retained reader. All original consumers stay attached to those versions, including the D5 VSTORE payload and the D7 VSTORE address. The different encodings also preserve the later raw R9 addresses. Early dates avoid five otherwise serialized definitions. The stock pooled placer independently emits 889 cycles for the original relative control and the combined startup candidate at the same issue counts. The peak number of live scratch words falls from 1,356 to 1,350. The remaining arithmetic volume is 51,992 lanes, 392 over the 860-cycle budget.

An SSA implementation can offer an absolute FLOW definition as another producer for a scalar whose address is proved constant for every supported layout. The new producer has the same SSA output and uses a scratch version proved zero through its issue. The allocator must preserve the extended lifetime and keep that zero version unmodified. The checked tape fixture realizes this choice at six existing carriers. The native emitter does not yet offer it.

## Move two vector definitions into the prefix

The original first VLOAD reads the header round count 16 under either ABI. Instead of constructing 16 by shifting the known vectors of twos and threes, broadcast that scalar at tick 1. A tick-0 FLOW immediate creates the scalar 4097, so its broadcast moves to tick 2. In the executable arm an existing stage address moves from FLOW to the vacated LOAD slot, preserving both port totals. Both vectors retain their original destinations. These are fixed-shape rewrites for the checked 16-round source.

The two [exact external R7 controls](sparse-splats.md) admit the same setup rewrite. Each still issues 51,590 arithmetic lanes and trades one LOAD for one FLOW. The original relative and literal versions use 850 and 818 FLOW issues respectively. The two moved vectors still depend on instructions before their broadcasts. They add no arithmetic producer at tick 0. The unchanged tick-0 vector comparison produces eight ones from initial zero. In both headers' finite-value analysis, no other ALU or VALU issue has all its result words proved in the set {0, 1}. The reassignment advances 21 arithmetic lanes out of the source-verified RAW suffix starting at tick 3. Its demand falls from 51,433 to 51,412 lanes, eight under the 860-cycle suffix capacity. The RAW cut starting at tick 1 still excludes 860 by 42 lanes and 859 by 102. The setup changes leave open the work needed to supply the R7 vectors themselves.

The full symbolic memory comparison passes for all executable variants. The supplier and frame check individually verifies 8,192 D5 cases, 32,768 D7 cases and 131,072 D9 cases under each of the two headers for the independent-address variant. The two external R7 variants preserve every final written word under their exact symbolic injections. Every changed program passes reference Values and frame replays on seeds 1, 67, 123 and 9241 under both header layouts.

## Reproduce

Run from the project root with assertions enabled. A fresh `OUT` directory is optional and stores the exact generated tapes for inspection.

```sh
PYTHONPATH=. uv run --locked python docs/research/shared-d7-staging/independent_stage.py
PYTHONPATH=. uv run --locked python docs/research/shared-d7-staging/independent_stage.py --output-directory "$OUT"
```

To repeat the matched stock placement, use the saved tapes above.

```sh
export PYTHONPATH=.:docs/research/scatter-alias-retiming:docs/research/ssa-gather-fields
placer=docs/research/interleaved-pooled-retiming/compare.py
uv run --locked python "$placer" "$OUT/control.json" \
  8183554bb62f27513865c6294f1584c3e8f83b55f7d73afaaadd83f498f7c279 "$OUT/stock-control" --policy stock
uv run --locked python "$placer" "$OUT/frontloaded_executable.json" \
  325d5c71796426ca5daa4429276c68b0619bed349ec2b8ee909582e9dc65fb22 "$OUT/stock-frontloaded" --policy stock
```
