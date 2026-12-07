# Synthesize affine bias producers together

The ordinary 889-cycle program builds runtime-uniform biases for R3,
R5 and R8 gather addresses. The same eight vectors supply all 32 query
groups. Discovery finds broadcast outputs with multiple VSELECT users,
recovers their scalar cones from typed SSA, and groups biases with the
same 32-bit coefficients on the incoming Tree and Index pointers. It
admits three families of four, two and two outputs. The singleton
broadcast used by later index steps stays outside the experiment.
Discovery does not rely on selecting any rounds or site IDs.

The compiler already shares the R8 Index product. The synthesis can
add a different intermediate, Tree minus that product, then add each
required offset. The grammar includes direct additions, subtraction,
the original arithmetic, reusing one required bias to make another,
and small FLOW immediates. Multiple consumers can share one issue and
one scratch interval. Each new literal costs a LOAD unless a verified
available producer or existing FLOW recipe supplies it. Each output
costs an eight-lane VBROADCAST. Incoming values are available at their
paid issue times. Z3 checks the selected circuits for arbitrary 32-bit
Tree and Index pointers with independent symbols.

## Matched measurements

The reduced open model has 37 candidate values and 120 instruction
recipes. Original uses the paid instruction encodings with free
scheduling. Forced requires the centred two-pointer helper. Open
allows that helper and retains the original. The solver minimizes
completion, then weighted arithmetic, total issues and scratch extent.
Scratch intervals charge selected inputs through their last read, all
intermediate words, and eight contiguous output vectors. The forced
shared circuit is one tick slower despite using fewer arithmetic issues.

| Reduced arm | Completion / bound | ALU | VALU | FLOW | LOAD | Deterministic time |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | 19 / 19 | 12 | 8 | 3 | 5 | .011655 |
| Forced helper | 20 / 20 | 5 | 8 | 7 | 2 | .039000 |
| Open | 19 / 19 | 5 | 8 | 7 | 2 | .022354 |

The physical model fixes unrelated issue dates, authenticates the
actual reaching versions of the inputs, pins outputs through their
existing consumers, and restricts new scalar storage to 19 reclaimed
addresses with checked free intervals. It minimizes weighted arithmetic
and total issues before completion. The claimed optimum is for the
generated instruction grammar and those physical placement constraints.

| Complete physical arm | Full cycles | ALU | VALU | FLOW | LOAD | STORE | Deterministic synthesis |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | 889 | 10,494 | 5,305 | 846 | 1,664 | 1,151 | .023854 |
| Forced helper | 889 | 10,490 | 5,305 | 846 | 1,664 | 1,151 | .099285 |
| Open | 889 | 10,490 | 5,305 | 846 | 1,662 | 1,151 | .290894 |

All solves use a two-unit deterministic limit, one worker and seed zero.
Both physical alternatives reproduce all 2,789 original main-memory
access addresses and STORE inputs and all 504 final written words
symbolically on each ABI. Both pass reference and frame replay for two
seeds on each ABI. The open witness reduces weighted arithmetic from
52,934 to 52,930 lanes. This is a checked physical rewrite of native
emission. No production compiler option selects it yet.

## Scope across the repeated program

The full SSA census recognizes 2,144 vector operations in its scoped
constant-scale affine grammar. It finds 32 connected multi-output
cohorts with identical roles. Each has four R3 instructions, three R5
instructions, four R8 gather instructions, and four later index
instructions. Independent review expanded the common uniform biases
onto their actual header-pointer definitions. The five demanded output
supports are 4, 6, 9, 10 and 11. The last output depends on ten private
bits and Tree. Its Index coefficient cancels modulo 32 bits. The
previous count of 14 included four spellings of correlated header
terms, which cannot serve as independent inputs for this bound.

The relaxation grants shared header-only work and treats Tree and the
ten private bits as independent boundary values. Within each lane,
an affine FMA with a uniform constant factor combines at most two
nonconstant operands. A VSELECT admitted by the affine grammar
combines one Boolean predicate with two branches of identical dynamic
coefficients. Even with perfect sharing, the final eleven-term output
needs ten binary gates per lane. Each current cohort issues eight VALU
and seven FLOW operations.

After the four-lane setup saving, the unchanged parts require 50,882
arithmetic lanes and 622 FLOW issues. At 860 cycles, the 32 cohorts
have room for at most 238 FLOW issues. Granting eight lane gates per
FLOW issue leaves 656 arithmetic lanes out of their minimum 2,560
lane gates. Whole-program arithmetic is at least 51,538 lanes against
51,600 available. The scoped retirement ceiling is 1,392 arithmetic
lanes at 860. The resource relaxation gives 860 as its minimum possible
horizon. It leaves 62 lanes of slack at that horizon and supplies no
feasible schedule. The proven setup rewrite still retires four
arithmetic lanes and two LOADs on the 889-cycle tape.

### The first output requires an additional gate

The same binary has Tree and Index pointer words (7, 2054) on the
frozen ABI and (8, 2055) on the local ABI. Under the fixed-coefficient
binary affine grammar, a terminal computation with exactly ten gates
over ten private Boolean inputs and a uniform source would be a
read-once tree. A first physical address appearing inside that tree
would be on its only uniform-dependent path. Its downstream multiplier
would have to map the one-word ABI displacement to the same one-word
displacement, which fixes the multiplier to 1 modulo 2^32. The same
multiplier would have to map a shared bit's coefficient from −12 to
−512. Z3 rejects those two equations in all 32 groups. If the first
physical address is outside of that minimal tree, it needs another
gate because it depends on both Boolean inputs and the actual header.

This raises the floor to eleven gates per lane. With the same outside
work and FLOW budget, the scope requires 51,794 arithmetic lanes at
860 and has minimum horizon 863. The test varies the actual ABI
pointers together, including their constant relative displacement.
It evaluates a shared binary on both ABIs and preserves its independent
Boolean SSA interface. It assumes there is no additional private
packed prefix or other proven relation between the Boolean inputs.
The result does not apply to an ABI-specialized program, a changed
layout or other instruction grammar. The previous support-only
860 floor is recorded separately.

An independent checker found all 1,024 ten-bit histories using one
fixed tree and 6,087 candidate Values words. Four physical runs per
ABI exercise the same logical histories and capture all five native
gather address ports. Each matches its exact predicted prefix address.
The runs also match the reference Values and preserve the header and
Tree. The [coverage receipt](coverage.json) records the five observed
prefix counts on each ABI.

### Materializing a shared bit prefix

The normalized endpoint forms use prefixes of length 3, 5, 8, 9 and
10 from the same ten bits. The first two physical endpoints are
Index + 245 − 3q3 and Index + 217 − 7q5. The three later endpoints
use Tree offsets 503, 1015 and 2039 minus the respective prefix.
The reduced solver pays nine rank extensions, each of the five
original demanded physical results, and all new shared literals and
broadcasts. Z3 checks exact original address equality for every
cohort with arbitrary independent 32-bit inputs.

| Group 0 arm | Worst consumer delay / bound | VALU | FLOW | LOAD | Scratch words | Deterministic time |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | 0 / 0 | 8 | 7 | 0 | 104 | .003225 |
| Forced normalized prefix | 1 / 1 | 22 | 5 | 3 | 34 | .850075 |
| Open | 0 / 0 | 8 | 7 | 0 | 104 | .047287 |

All three rows prove the full lexicographic objective, including
scratch extent after delay and weighted arithmetic. The receipts
reproduce byte-for-byte under Python hash seeds 17 and 57.

The reduced model keeps the actual external read dates and bit
availability. Original uniform suppliers stay paid outside this
slice. Forced charges five new bias broadcasts and three scale
broadcasts, including their scalar producers. Even after amortizing
all of that setup across groups, fourteen VALU issues replace eight
VALU and seven FLOW per group. Ignoring all resource and header
setup pressure, normalizing the last bit and then materializing the
address would miss the existing first use in 16 R3 groups, 13 R5
groups, and 21 R8 groups, affecting 26 distinct groups. The open
control chooses the original. This is a paid reduced model and
whole-input causal screen. No normalized full tape is claimed.
See [the rank receipt](rank-receipt.json).

## Reproduce

Generate the input with the
[ordinary public portfolio command](../public-joint-packet-portfolio/README.md#reproduce-from-the-compiler).
The specimen is the graded, frame-preserving height-10, batch-256,
16-round greedy tape from commit 2d08f32904b1. Its ordered instruction
SHA-256 is 0739876a8d7af9a99b540193006d185cc84ca43a02a62ad889e38afb43e206e6.
See [the physical receipt](receipt.json) for the input hash, instruction
hashes, selected schedules and solver rows, and
[the family receipt](family-receipt.json) for the support census and
port relaxation.

    PYTHONPATH=. python scripts/build_slot.py run --slot S --who affine-bias-circuit \
        --purpose 'Solve and replay shared affine bias circuits' --minutes 8 -- \
        python docs/research/paid-affine-circuit/study.py "$SSA_889" "$KERNEL_889" \
        "$RECEIPT" --physical-out "$OPEN_TAPE" --forced-physical-out "$FORCED_TAPE" --budget 2
    PYTHONPATH=. python docs/research/paid-affine-circuit/census.py "$SSA_889" "$FAMILY_RECEIPT" \
        --kernel "$KERNEL_889" --setup-receipt "$RECEIPT"
    PYTHONPATH=. python scripts/build_slot.py run --slot S --who affine-rank \
        --purpose 'Price normalized rank and its exposed address outputs' --minutes 5 -- \
        python docs/research/paid-affine-circuit/rank.py "$SSA_889" "$RANK_RECEIPT"
    PYTHONPATH=. python docs/research/paid-affine-circuit/cover.py "$FAMILY_RECEIPT" "$KERNEL_889" "$SSA_889"
