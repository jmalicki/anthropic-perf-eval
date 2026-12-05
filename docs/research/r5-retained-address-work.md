# Native round-5 address work

The ordinary 883 tape and the streamed four-field slim tape each issue 56 vector FMAs attributed to round-5 index/address work. On both tapes, 32 FMAs directly supply the 256 gather addresses, and the other 24 FMAs have no observed consumer outside those final FMAs. Public 861 issues 32 final FMAs with no private intermediate. The result is identical for frozen seeds 123 and 9241. Each trace checks all final Values against the reference. [The exact reaching-use audit](../../scripts/research/r5_retained_address_work.py)

| Tape | Final address FMA lanes | Private intermediate FMA lanes | Total |
| --- | ---: | ---: | ---: |
| Ordinary 883 | 256 | 192 | 448 |
| Streamed four-field slim | 256 | 192 | 448 |
| Public 861 | 256 | 0 | 256 |

The archived ordinary SSA also contains 24 private R5 select → FMA → FMA chains for which both shifted vector biases already have explicit preceding definitions. The other eight R5 groups use a one-FMA route. The scalar factor in the public FMA depends on a different packet layout. It is selected from the magnitudes −24 and −16, and then multiplied by the ordinary late digit plus one. That product would introduce a cross term in the ordinary compiler's additive bias, where the late correction is independent of the early digit. [Physical packet formulas](../studies/packet-fma-recurrence.md) · [Streamed control](https://github.com/jmalicki/anthropic-perf-eval/pull/683)

The existing affine-bit-join matcher uses `select(early, C1, C0)`, then `m*a+bias`, then `w*late+partial`. For Boolean `late`, it can replace the partial FMA with a selection of `C1+w` and `C0+w` and a selection between that shifted bias and the original one. The final FMA consumes the chosen bias. It trades one VALU for two FLOW issues and reuses the existing vector biases. No packet data, addressing convention, or memory version changes. The same shape can also occur in other rounds. [Identity and earlier open-model study](affine-bit-join-861.md)

Use `--transform affine-bit-join` to apply the matcher after deferred packet addresses are installed and before scheduling, or `--cpsat-affine-bit-join` to offer both implementations. Omit both flags to compile the original. The eager and open modes use the same matcher and operation templates.

```sh
python -S -m scripts.research.r5_retained_address_work "$ORDINARY" "$PUBLIC_861" "$SLIM"
./scripts/test.sh rust-shallow affine_bit_join -- --nocapture
```

The compact instruction-list SHA-256 values identify the traces:

- Ordinary `4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b`
- Public 861 `e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4`
- Slim `11449722b95a3adafcc4859745df6101d564436f675fa3b15c870a3240cb64e4`
