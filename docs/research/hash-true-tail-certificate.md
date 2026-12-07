# Can the merged hash emit the true word without a repair XOR?

The packed 881 tape spends 768 arithmetic lanes restoring the true hash, 256 each after rounds 8, 9 and 15. Removing all three restores would save 768 lanes before accounting for branch consumers and setup. The finite certificates below exclude several ways to do that while keeping the current one-word hash interfaces. No tested form removes a restore.

## The exact target

Let `x` be the masked word from the existing hash head. With the constants in the frozen benchmark, the current program computes

```text
J(x) = (33*x + C2 + C3) XOR (16896*x + (C2 << 9))
E(x) = 9*J(x) + C4
F(e) = e XOR (e >> 16)
true(x) = F(E(x)) XOR C5
```

Arithmetic wraps at 32 bits. The current true-output path costs seven instructions from `x`. A six-instruction common-fold version has four instructions available before the final shift and XOR. A common fold with a low-bit-preserving prefix must still shift by 16. The odd first slope of `J` and the odd multiplier of `E` carry a flip of input bit 31 to bit 31 of `E`. The even second slope of `J` leaves its branch unchanged. The target then changes bits 31 and 15, and a low-bit-preserving prefix can change only bit 31 under that input flip. The fold at 16 is its own inverse and distributes over XOR, so the replacement prefix must be `E(x) XOR F(C5)`. The checker verifies the fold identity at 32 bits.

## Prefix families ruled out

The candidate operators in these families commute with low-word projection. A full-width candidate must therefore satisfy each sampled residue equation. The checker also verifies that legal 30-bit inputs on an all-zero tree realize every low 11-bit residue of `x` at each of rounds 8, 9 and 15. The initial values 0 through 18,465 suffice.

| Candidate prefix | Queries | Width | Result |
|---|---:|---:|---|
| Two affine branches joined by XOR, then an odd affine decoder. Both branches can see a common retuned head mask | 1 | 11 | UNSAT |
| Same circuit with one branch reading the existing unmasked head tap and the other a retuned head mask | 2 | 4 for the odd-slope raw branch, 11 for the even-slope raw branch | UNSAT |
| XOR of two polynomials, each with arbitrary coefficients through degree eight | 1 | 11 | UNSAT |
| Two affine words, a shared XOR, AND or OR, then one FMA using the joined word and any available input, branch word or prepared constant | 102 | 11 | UNSAT |
| Two affine words and two XOR, AND or OR gates, with the original input or a prepared constant in the third leaf | 36 | 11 | UNSAT |

The head-tap checks allow the existing C1 XOR to change for free and cover the ordinary shared input as the zero-mask case. The XOR of polynomial words includes any prefix that uses at most three FMAs before its only XOR. The live-join FMA cases include dynamic multipliers and dynamic addends. The two-gate cases allow either wiring order for the third leaf. They keep both affine producers ahead of the gates.

These checks prune six-slot true suffixes. The earlier analysis prunes several five-slot lazy suffixes with a different target. [Lazy suffix certificate](hash-suffix-pruning.md)

## Moving the repair across a raw gather

For the ordinary lazy carrier, one raw-node XOR gives the next hash head its expected input XOR C5. A different affine common-fold head cannot correct that by retuning its affine multiplier, bias or shift, even if the subsequent middle may implement any low-bit-preserving permutation. A permutation of that kind can only keep or flip parity by a constant. An odd affine multiplier is necessary for the head to preserve all input words. The unshifted low bits of the two affine heads therefore agree up to a constant. After canceling them, the highest essential input bit in the required parity is bit 19, which forces shift 19. The remaining equation asks for bit 19 of `a*y+c` to equal bit 19 of `4097*(y XOR C5)+C0`, allowing either polarity via the addend. The two 20-bit queries for C5 and its complement are UNSAT on 132 samples each.

An instruction-selection search can now skip the tested true-prefix grammars and a retuned affine head after the ordinary raw join. An open candidate is a common-fold prefix with a quotient or ceiling-division operation replacing one of the prefix operators. Division does not commute with low-word projection, so that candidate needs full-width samples and exact equivalence before a schedule comparison. An independently computed nonpolynomial shifted branch or a change to the state/payload interface also remains open.

## Reproduce

The tape census pins the ordered compact instruction digest `dbb19d418e9c48e12b6397844bbc703a595187b55f8cf63711cb07d9cdf7fee3` and uses seeds 123 and 9241. The solver checks run with Z3 4.15.8 and a limit of 25,000,000 resource units per query. The output includes consumed resource units and leaves resource-limited cases as UNKNOWN. The tape is optional for replaying the certificates. [Packed tape provenance](ordered-scratch-tail/README.md#full-size-native-result) · [Tape builder](https://github.com/jmalicki/anthropic-perf-eval/pull/469)

```sh
uv run --locked python -m scripts.research.hash_true_tail_certificate
uv run --locked python -m scripts.research.hash_true_tail_certificate --packed-tape early-header-packed.kernel.json
```
