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
instructions. The five demanded outputs have support sizes
4, 7, 11, 13 and 14. The port relaxation treats these boundary values
as independent. A lane-wise binary affine gate can combine two
nonconstant operands. The last output needs at least 13 gates per lane
even with perfect sharing. Each current cohort issues eight VALU and
seven FLOW operations.

After the four-lane setup saving, the remainder of the program
requires 50,882 arithmetic lanes and 622 FLOW issues outside these
cohorts. At 860 cycles, the cohorts can use at most 238 FLOW issues.
Even granting eight lane gates per FLOW issue, 1,424 of their minimum
3,328 lane gates require arithmetic. Whole-program arithmetic is at
least 52,306 lanes against 51,600 available. The scoped retirement
ceiling is 624 arithmetic lanes at 860. Varying the horizon gives an
871-cycle lower bound for this family. This argument allows arbitrary
placement within the budget and assumes the noncohort instructions
and supplied boundary values stay fixed. Alternative layouts,
relationships between boundary values, and higher effective fan-in
require their own model.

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
