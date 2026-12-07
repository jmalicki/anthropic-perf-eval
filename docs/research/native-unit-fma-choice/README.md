# Scheduling vector multiply-adds by one or minus one

`--cpsat-unit-fma-choice` offers the original full-width vector FMA and an
equivalent add or subtraction. For each word, `c + 1*x = c + x` and
`c + (-1)*x = c - x` modulo 2³². Either multiplication position may supply
the coefficient. The option is off by default. Use `--transform unit-scale-fma` [for eager lowering before greedy scheduling](../unit-scale-fma.md).

The coefficient comes from a scalar broadcast whose selectable literal encodings
all agree, or from equality of one vector with itself. The latter requires either
the authenticated reserved-zero span or the same full input to survive in the
alternate, so a potentially faulting prefix cannot disappear with the comparison.
Explicit order edges, hidden operands and unauthenticated vector menus prevent
an offer. A forced ALU-only policy also prevents the offer because the alternate
currently issues on VALU.

The original form supplies the greedy hint. Both arms preserve decomposed address
readers and their native memory operations. A multiplier producer serving only
replaced readers can become absent; a shared multiplier or named constant supplier
stays live. The alternative model retains a `ConstChoice` scalar literal even
when its broadcast disappears.

The reduced native address fixtures ran single-worker seed 0 with one
deterministic unit per arm and zero objective gap. All reported lower bounds
equal the scheduled cycle count. Lowered executions agree with the expected
complete memory on the two header fixtures, including wrapped data words.

| Coefficient source | Original | Forced addition | Open | Open selected |
| --- | ---: | ---: | ---: | --- |
| Scalar broadcast | 6 | 5 | 5 | Addition |
| Reserved-zero self-equality | 5 | 5 | 5 | FMA |
| Self-equality of retained input | 6 | 5 | 5 | Addition |

The existing subtraction fixture still improves 6 to 5. Negative cases cover a
nonunit literal, incorrect scalar encoding, alternate vector menu, unretained
equality input, written reserved zero, independent ordering and a forced ALU
policy. The affine bit-join offer still refuses coexistence with this group.

The pinned full native tape contains 32 such R9 FMAs and one exclusive multiplier broadcast. The existing fixed-calendar proof retired that broadcast and its literal, saving eight arithmetic lanes and one LOAD at the original 883-cycle makespan. We independently reproduced the published native input and output tape digests and replayed whole memory under both ABIs at seeds 123 and 9241. The native offer models the broadcast saving while retaining both implementations. The fixed-calendar result also includes literal retirement. A full native schedule or speedup with the open choice has not been established. [Fixed-calendar proof and native greedy experiment](../calendar-unit-fma.md)

To compare on the full reserve plan, use the existing full-kernel driver and set `cpsat_unit_fma_choice` to `False` or `True` in its `options` dictionary. Keep the worker, seed and deterministic budget the same on both runs. [Native CP-SAT driver](../native-883-cpsat.md)

```sh
./scripts/test.sh rust-shallow unit_fma -- --nocapture
```
