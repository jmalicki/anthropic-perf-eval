# A subtraction choice for vector multiply-add by minus one

`--cpsat-unit-fma-choice` offers an alternative for a full-width vector multiply-add whose first or second operand is a broadcast of an exact scalar −1. On every lane, `c + x*(-1)` and `c - x` produce the same word modulo 2³². The matcher requires an unambiguous scalar literal and broadcast. It does not infer a coefficient from a benchmark round or address range.

Whole-kernel CP-SAT can keep the original multiply-add or select the vector subtraction. The ordinary greedy hint uses the original form. Both preserve the vector destination, including decomposed scalar address readers, and leave memory effects and their footprints in place. The offer checks the literal annotation against its encoded immediate and refuses independent ordering edges on the removed dependency chain. Shared multiplier broadcasts stay when other selected readers need them. A broadcast with only replaced readers can disappear. The current alternative-group encoding keeps a `ConstChoice` literal mandatory, even when the broadcast has disappeared. It also keeps the optional subtraction on VALU. The arithmetic identity alone does not establish an improved schedule or a per-engine saving from scalarization.

The address-pack fixture checks the original and the open scheduler under the same one-unit deterministic budget and replays the allocated, lowered memory operations. Independent controls check both operand orders, the address lane's two possible definers and refusal for a coefficient of −2. The affine bit-join offer still rejects coexistence with a unit-FMA group. The tests run in the ordinary CP-SAT Rust suite.

The pinned full native tape contains 32 such R9 FMAs and one exclusive multiplier broadcast. The existing fixed-calendar proof retired that broadcast and its literal, saving eight arithmetic lanes and one LOAD at the original 883-cycle makespan. We independently reproduced the published native input and output tape digests and replayed whole memory under both ABIs at seeds 123 and 9241. The native offer models the broadcast saving while retaining both implementations. The fixed-calendar result also includes literal retirement. A full native schedule or speedup with the open choice has not been established. [Fixed-calendar proof and native greedy experiment](../calendar-unit-fma.md)

To compare on the full reserve plan, use the existing full-kernel driver and set `cpsat_unit_fma_choice` to `False` or `True` in its `options` dictionary. Keep the worker, seed and deterministic budget the same on both runs. [Native CP-SAT driver](../native-883-cpsat.md)

```sh
./scripts/test.sh rust-shallow unit_fma -- --nocapture
```
