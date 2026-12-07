# Pruning five-slot native hash suffixes

The six-slot lazy suffix starts from the masked word `b`, uses the
merged two-FMA middle and finishes with the affine tail and a shift-XOR
fold. This study excludes the five-slot family that uses a three-slot
prefix with up to two prepared-constant affine FMAs and one Boolean
gate before that fold. A separate upper-half test excludes any polynomial
shifted branch in a split fold. Both tests can guide a synthesis search
before it assigns full-width coefficients.
[Native operation census](public-hash-traces.md)

## Force the final shift

Write the actual pre-fold word as

```text
E(b) = 9 * ((33*b + 0xe9f8cc1d) XOR (16896*b + 0xaccf6200)) + 0xfd7046c5
H(b) = E(b) XOR (E(b) >> 16)
```

All operations use 32-bit words. An affine, polynomial or Boolean
prefix preserves equality of low input bits in its low output bits.
Flipping input bit 31 can therefore change only bit 31 of either such
branch. For `E` the change is exactly `0x80000000`. Its lazy folded
output changes by `0x80008000`. A candidate
`P(b) XOR (Q(b) >> s)` with both branches preserving low-bit equality
must shift by 16 to produce bit 15. A zero shift or a shift of at least
32 leaves bit 15 unaffected.

For a common-word fold with `P=Q=G`, invert the fold by XORing the word
with all its successive shifts by `s`. The inverse at shift 16 is the
fold itself, so the necessary prefix is exactly `E`. This conclusion
also holds on the legal first-round domain. Pre-head inputs 0 through 6
supply parity witnesses against every other positive shift class.
Pre-head input 0 excludes the constant-zero fold. Inputs 0 through
2746 give all 2,048 residues of the masked word modulo 2^11.

## Exclude short common prefixes

Let `A` and `B` be arbitrary prepared-constant affine FMAs and let
`op` be XOR, AND or OR. Two affine FMAs and one Boolean gate can be
ordered as a parallel combination `A(b) op B(b)`, a serial form
`B(A(b) op b)`, or a serial form `B(A(b) op k)` with a prepared
constant `k`. Consecutive affine stages can be composed. An unused
input, a repeated Boolean operand or a shorter prefix falls in one
of these forms or gives a constant.

Exhaustive coefficient lifting starts with residues modulo one.
At each width it tries both values of the next bit of every
coefficient and checks all input residues at that width. A wider
candidate must project to a surviving narrow candidate. In the
serial forms, an odd target difference at inputs 0 and 1 determines
the outer affine coefficients from the inner word. An even inner
difference cannot produce that target.

| Form | Surviving inner or joint coefficient tuples at width 10 | Width with zero survivors |
| --- | ---: | ---: |
| Parallel XOR | 16 | 11 |
| Serial XOR with input | 8 | 11 |
| Parallel AND or OR, each | 3 | 11 |
| Serial AND or OR with input, each | 2 | 11 |
| `A(b XOR k) XOR l` | 16 | 11 |
| `A(b XOR k) XOR b XOR l` | 0 | 3 |

The last two rows also exclude the orderings of one affine FMA and
two XORs. The final mask is determined by the output at zero. The
last row allows both masks to vary independently, which also covers
the smaller grammar where the input mask must be reused.

An arbitrary integer-coefficient polynomial is excluded by the
14th forward difference at input 2. It equals 1024 modulo 2048.
For any integer-coefficient polynomial the 14th forward difference is
divisible by 14!, as seen by expanding in falling factorials.
Since 14! contains 11 factors of two, that difference must be zero
modulo 2048. This also excludes prefixes whose FMAs have two dynamic
multipliers when all other operations in the prefix are polynomial.

For a serial gate with a constant, the 11-bit target is a permutation.
An AND with any zero bit or an OR with any one bit can only discard
information and therefore must be the identity gate. A serial XOR
mask needs a separate argument. The target is affine modulo 2^10.
Odd inner and outer multipliers are required, so the word map
`z XOR k` must itself be affine modulo 2^10. The identity
`z XOR k = z + k - 2*(z AND k)` then makes `z AND k` affine modulo
2^9. Its values at zero and one force the low nine bits of the mask
to be all zero or all one. Complementing the mask and adjusting the
outer affine, then absorbing bit 10 as a constant offset, leaves
masks 0 and 512 modulo 2048.

Both normalized masks give a constant difference at step 512.
The inner affine increases by 512 or 1536 because its multiplier is
odd. Toggling mask bit 9 adds the same correction for every inner
word under either increment. The target differences at inputs 0 and 1
are instead 1536 and 512 modulo 2048.

## Exclude a polynomial shifted branch

The previous shift argument permits a separate unshifted branch
`P`. Consider inputs `b = 2^16*t`. The low half of `P(b)` is
constant by low-bit equality. If the shifted branch `Q` is a
polynomial, all powers of `b` beyond the linear term vanish modulo
2^32 on this slice. Its high half is therefore affine in `t`.
The low half of `E(b)` is also constant. Matching the actual lazy
output would require the high half of `E(b)` to equal an affine
function of `t` XORed with a constant.

The required function fails this test already modulo 64. The exact
coefficient lift counts are 2, 4, 4, 4, 4, 0. All 64 residue classes
also occur on the first-round domain. Inverting the real hash head
finds one legal 30-bit pre-head value for every class by stride
index 1209. Low-bit equality makes the checked six upper bits depend
only on the residue of `t` modulo 64.

The split-fold test can prune a shifted affine FMA or a larger
arithmetic-only chain before synthesizing the other XOR operand.
The study leaves separate nonpolynomial shifted branches, different
final operators, multiple shifts and data-dependent shifts open.

## Reproduce

```sh
uv run python -m scripts.research.hash_suffix_certificate --rlimit 2000000
```

The report includes shift witnesses, all coefficient lift counts,
the polynomial obstruction and four independent Z3 checks. Each
QF_BV check has a deterministic resource limit and a fixed seed.
The checks cover low-width affinity, the high-bit flip, the
normalized mask differences and the strided upper-half exclusion.
