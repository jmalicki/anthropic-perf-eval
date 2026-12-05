# A subtraction choice for vector multiply-add by minus one

`--cpsat-unit-fma-choice` offers an alternative for a full-width vector multiply-add whose first or second operand is a broadcast of an exact scalar −1. On every lane, `c + x*(-1)` and `c - x` produce the same word modulo 2³². The matcher requires an unambiguous scalar literal and broadcast. It does not infer a coefficient from a benchmark round or address range.

Whole-kernel CP-SAT can keep the original multiply-add or select the vector subtraction. The ordinary greedy hint uses the original form. Both preserve the vector destination, including decomposed scalar address readers, and leave memory effects and their footprints in place. The offer checks the literal annotation against its encoded immediate and refuses independent ordering edges on the removed dependency chain. Shared multiplier broadcasts stay when other selected readers need them. A broadcast with only replaced readers can disappear. The current alternative-group encoding keeps a `ConstChoice` literal mandatory, even when the broadcast has disappeared. It also keeps the optional subtraction on VALU. The arithmetic identity alone does not establish an improved schedule or a per-engine saving from scalarization.

The address-pack fixture checks the original and the open scheduler under the same one-unit deterministic budget and replays the allocated, lowered memory operations. Independent controls check both operand orders, the address lane's two possible definers and refusal for a coefficient of −2. The tests run in the ordinary CP-SAT Rust suite.

The pinned full native tape contains 32 such R9 FMAs and one exclusive multiplier broadcast. An independent physical substitution and liveness replay retired that broadcast and its literal, saving eight arithmetic lanes and one LOAD at the original 883-cycle makespan. The native option can realize the broadcast saving without committing the program to any particular mode combination. The physical result is the evidence for work removed on this source and includes the literal retirement that the current choice model does not price. A full native schedule or speedup with the open choice has not been established. [Full-source matcher and replay](../native-gather-select-fusion/README.md)

```sh
./scripts/test.sh rust-shallow unit_fma -- --nocapture
```
