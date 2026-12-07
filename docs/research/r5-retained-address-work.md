# Native round-5 address work

The ordinary 883 tape and the streamed four-field slim tape each issue 56 vector FMAs attributed to round-5 index/address work. On both tapes, 32 FMAs directly supply the 256 gather addresses, and the other 24 FMAs have no observed consumer outside those final FMAs. Public 861 issues 32 final FMAs with no private intermediate. The result is identical for frozen seeds 123 and 9241. Each trace checks all final Values against the reference. [The exact reaching-use audit](../../scripts/research/r5_retained_address_work.py)

| Tape | Final address FMA lanes | Private intermediate FMA lanes | Total |
| --- | ---: | ---: | ---: |
| Ordinary 883 | 256 | 192 | 448 |
| Streamed four-field slim | 256 | 192 | 448 |
| Public 861 | 256 | 0 | 256 |

The archived ordinary SSA also contains 24 private R5 select → FMA → FMA chains for which both shifted vector biases already have explicit preceding definitions. The other eight R5 groups use a one-FMA route. The scalar factor in the public FMA depends on a different packet layout. It is selected from the magnitudes −24 and −16, and then multiplied by the ordinary late digit plus one. That product would introduce a cross term in the ordinary compiler's additive bias, where the late correction is independent of the early digit. [Physical packet formulas](../studies/packet-fma-recurrence.md) · [Streamed control](https://github.com/jmalicki/anthropic-perf-eval/pull/683)

For the ordinary header, the native bias changes by −8 with the early digit and −4 with the late digit. Suppose the same four address corrections could come from one independent product `x(early) * y(late)` plus a common offset. Their first differences would require `Δx*y(0) = −8` and `x(0)*Δy = −4` modulo `2^32`. Thus `Δx` has at most three factors of two and `Δy` at most two. Their product cannot vanish modulo `2^32`, even though the native bias has zero mixed difference. The public product recipe requires a different address-coordinate layout or an additional correction for this native layout.

The existing affine-bit-join matcher uses `select(early, C1, C0)`, then `m*a+bias`, then `w*late+partial`. For Boolean `late`, it can replace the partial FMA with a selection of `C1+w` and `C0+w` and a selection between that shifted bias and the original one. The final FMA consumes the chosen bias. It trades one VALU for two FLOW issues and reuses the existing vector biases. No packet data, addressing convention, or memory version changes. The same shape can also occur in other rounds. [Identity and earlier open-model study](affine-bit-join-861.md)

Use `--transform affine-bit-join` to apply the matcher after deferred packet addresses are installed and before scheduling, or `--cpsat-affine-bit-join` to offer both implementations. Omit both flags to compile the original. The eager and open modes use the same matcher and operation templates. They certify every available constant encoding before treating an operand as a uniform word. The eager pass leaves a miss or an already ordered graph intact. Scheduling certificates and forced shift IDs from the original graph cannot be reused with eager substitution.

## Matched native packet build

The height-7, batch-64, seven-round reduced plan admits seven affine joins on the reconciled native compiler at `a05e50a78`. Every arm used the same plan, forced constant LOAD and VSELECT encodings, one worker, seed zero, and a configured budget of three deterministic units. CP-SAT exceeded the configured limit by different amounts. The comparisons record feasible incumbents and bounds at the actual stopping points.

| Implementation | Physical cycles | Solver bound | Joins taken | Deterministic time consumed | VALU | FLOW |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | 134 | 117 | 0 | 5.076527087 | 700 | 92 |
| Eager | 131 | 116 | 7 | 5.576549400 | 693 | 106 |
| Open | 134 | 116 | 0 of 7 | 3.706742690 | 700 | 92 |

All three lowered tapes passed the symbolic stored-values proof and both header layouts on seeds 123 and 9241. The eager tape replaces seven VALU issues with fourteen FLOW issues. All three builds issue 422 ALU, 175 LOAD, and 23 STORE operations. The 131-cycle tape is a feasible result of the eager compiler path. The consumed deterministic work differs across arms. The historical compiler produced the same incumbent and bound pairs with different consumed times. [Historical native build, replay and solver output](https://github.com/jmalicki/anthropic-perf-eval/actions/runs/47580136432)

```sh
python -S -m scripts.research.r5_retained_address_work "$ORDINARY" "$PUBLIC_861" "$SLIM"
./scripts/test.sh rust-shallow affine_bit_join -- --nocapture
for mode in original forced open; do
  PYTHONPATH=. uv run python docs/research/affine_bit_join_eager_compare.py "$mode" "$OUT-$mode"
done
```

The compact instruction-list SHA-256 values identify the traces:

- Ordinary `4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b`
- Public 861 `e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4`
- Slim `11449722b95a3adafcc4859745df6101d564436f675fa3b15c870a3240cb64e4`
