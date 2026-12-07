# Reserved-zero equality in native two-bit paths

The two-bit path proof accepts the vector equality that vector-constant
materialization emits using the same immutable reserved scratch scalar in
both argument slots. In each lane, both reads have the same address.
That establishes equality without assuming the neighboring scratch words
are zero. A written or lane-owned reserved register still fails the
existing zero check. The pass authenticates physical constant alternatives
and checks every duplicate tagged supplier before using nominal values,
because dead-code elimination can expose a later supplier.

The ordinary h10/b256/r16 packet input now exposes 32 R1 sites once the
optional path transform is requested. The all-C layout later eliminates
all 32 updates because it consumes branch bits directly. Its native
932-cycle tape is byte-identical to the original and the physical fallback
remains 929 cycles. A paid reduced h5/b32/r5 packet input keeps four
rewrites available. The path change is optional and this comparison
retains the original as the faster reduced placement.

| Reduced native arm | Incumbent | Bound | Configured deterministic budget | Actual deterministic time |
| --- | ---: | ---: | ---: | ---: |
| All original | 114 | 71 | 0.25 | 0.376419 |
| All four rewritten | 118 | 71 | 0.25 | 0.384792 |
| Open two-emission portfolio | 114 | 71 | 0.125 each | 0.256327 |

For the open reduced diagnostic, each complete emission gets a separate
solve. The best verified incumbent and minimum certified bound apply
to the union of these two emissions. Mixed per-site choices are outside
that diagnostic. Native presolve can consume more than the configured
budget. All four solves passed the symbolic checker and replay on both
ABIs, using seeds 123 and 9241.

```sh
python docs/research/native-two-bit-zero-equality/reduced.py "$OUTPUT"
```
