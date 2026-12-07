# Carrying a relocated D5 packet address into graded D7

The graded D7 table stays at its original address, with its children read
from lanes 5 through 7. Let `I = Tree + 2047`, `H = Tree - 1`,
`j = 4*b0 + 2*b1 + b2`, and `r = 4*j + 2*b3 + b4`. The required
R7 ancestor address is `P00 = H + 504 - 16*r`. Both proposals keep all three
live words per D3 row, all five per D5 row, and the same eight-word
physical read widths. Neither changes the D7-to-R9 address relation.

## Two instructions using a masked physical address

Set `P3 = I + 47 + 64*j`. The original signed R5 structure can use
`P5 = P3 + select(b3, 5, 23) * (b4 - 2)`. Its four first-prefix starts
relative to `I` are `[1, 24, 37, 42]`. With the seven- and eight-word
headers, `I` is `2048 + 6` or `2048 + 7`. The two physical pointers for
each rank round down to the same word:

```text
masked = P5 & -16
P00    = (Tree + 2551) - masked
```

Every rank forces its relative start into the interval
`[16*r - 6, 16*r + 8]`. The D3 pitch is therefore 62 through 66 in this
linear family. CP-SAT proves a minimum of 503 words including every
read window, with three movable eight-word banks. Independent finite
enumeration finds exactly three eligible linear placements. They all
need 32 unaligned eight-word covering stores. The physical example
keeps unused bank windows at `I + 16`, `I + 56` and `I + 80` outside
both the payload and its full setup stores.

The model refuses the fixed banks at offsets 56 through 79 because
rank 4's allowed starts are 58 through 72. It also refuses a 256-word
Indices-only aperture. The original signed D3 form cannot reach these
natural-order mask bins. With the other bits fixed, its four starts for
`b1,b2` satisfy `2*p01 - p00 = 2*p11 - p10`. The canonical quantizer puts
the two sides eight full bins apart before allowing at most 42 words of
combined residue. These refusals concern the fixed natural-order mask
family. Other encodings and bit permutations have different constraints.

## One instruction using the modular five-word stride

Keep the original R7 banks at `I + 56`, `I + 64` and `I + 72`. Place D3 at
`P3 = I + 240 + 20*j`. Compute the R5 digit with a paid bias and FMA:

```text
low   = b4 - 32
digit = multiply_add(b3, 2, low)
P5    = multiply_add(digit, 5, P3) = I + 80 + 5*r
```

A single R7 multiply-add now gives the required ancestor address:

```text
m     = -16 * inverse_mod_2^32(5) = 0x33333330
B     = Tree + 503 - m * (I + 80)
P00   = multiply_add(P5, m, B)
```

The modular model proves a minimum read-inclusive extent of 388 words
in this family with the fixed banks. The D5 payload occupies
`I + [80,240)`. The D3 payload starts at `I + 240` and its last full
window ends at `I + 388`. This layout changes the R5 expression and
uses Tree for D7 as in the graded source. It has a different storage
domain from the joint signed carry where D7 occupied the same slab.

## Arithmetic, memory order and live values

The modular arm pays one vector subtraction at R5 for `b4 - 32`, a
digit FMA and a pointer FMA per group. The masked arm uses a step
select, the `b4 - 2` subtraction and a pointer FMA. Both counts assume
normalized branch bits. A source supplying only the lazy word can
use `lazy & 1` before subtracting 32. That adds one VALU per R5 group
relative to obtaining `b4 - 2` from `lazy | -2`. The digit FMA
replaces the step select and can shift work from FLOW to VALU. The
`32` and `5` operands need shared loaded or materialized words and
broadcasts when they are unavailable in the original graph.

The cold modular R7 bias can use one literal LOAD for `m`, two FLOW
immediates for `I + 80` and `Tree + 503`, two scalar ALU slots to
multiply and subtract, and two broadcasts. A direct precomputed affine
bias alternatively uses scalar coefficients `0xccccccd1` and
`0x9999b627` with a multiply and add, plus the multiplier word. The
masked arm needs one mask constant, one FLOW for `Tree + 2551`, and
two broadcasts. With 32 groups the bodies cost 32 modular or 64
masked VALU issues to produce `P00`. The existing final D7 child
address calculation and D7 readout remain the same.

D3 has two uses per group, at R3 and R14. If its rank is already live,
each visit needs one address FMA. With the three explicit bits it
needs two more rank FMAs, so rebuilding rank at both visits costs up
to 128 additional vector issues across the 64 visits. The fixture
rebuilds the address and rereads D3 at the revisit. A production
schedule must preserve or rematerialize its origin and pitch. Reusing
`P5` at R7 also extends its live interval across R6 if the original
pointer died after R5. Fully overlapping the 32 groups would keep
256 additional scratch words live. No bank store or load savings are
credited without proving their other readers and scratch bindings.

| Physical storage census | Graded source | Masked | Modular |
| --- | ---: | ---: | ---: |
| Minimum unaligned eight-word D3/D5 setup stores | 27 | 32 | 28 |
| Aligned eight-word setup stores | 29 | 40 | 28 |
| Values words touched by the unaligned setup cover | 106 | 128 | 56 |
| Initial aligned Values loads needing setup order | 17 | 24 | 11 |
| Values output blocks touching full R14 D3 windows | 5 | 8 | 11 |
| D5 read windows touching Values | 16 | 16 | 0 |

The minimum cover assumes arbitrary setup lane packing. It excludes
address setup, operand moves and the separate R7 banks. Initial
Values loads touching a setup window must read before that write.
Output stores touching the R14 windows must follow the D3 read. The
relative overlaps are identical on the two header layouts. The
Values-only contract needs no extra restore for either D3/D5 layout
once final output stores replace every overwritten Values word. It
continues to permit the unchanged graded D7 overwrite. A separate
full-frame version using dedicated eight-word D7 snapshots would
need 64 LOAD and 64 STORE issues for the 511-word graded Tree interval
and up to 512 simultaneously live words if all snapshots were kept
in scratch. An existing reaching version or an earlier restore may
change that price. Neither witness establishes those full-frame
lifetimes or a whole-kernel cycle gain.

Both D3 pitches exceed the existing packet option's eight-word stride
limit. Compiler integration needs a sparse placement whose physical
row pitch is independent of its three-word payload width. Raising the
stride limit on the dense initializer would also materialize padding
and would charge a different setup program.

## Reproduction

CP-SAT used one worker, seed zero and one deterministic unit per
control. The masked optimum and signed-D3 refusal consumed 0.0000864
and 0.0000621 units, respectively. The modular optimum consumed
0.00000863 units. Independent 32-bit Z3 counterexample queries were
UNSAT on both header choices, consuming 5,536 and 5,857 deterministic
resources for the masked and modular cases. The physical straight-line
fixture runs on both ISA implementations. It checks 32 D5 ranks,
both D7 descendants, all demanded fields and the repeated D14 D3
loads per ABI. It uses fixture payload producers and serial issue to
check the address and readout contract.

```sh
# Run the finite certificates under the solver slot.
python docs/research/quantized-d5-carry/solve.py
PYTHONPATH=. python docs/research/quantized-d5-carry/replay.py
```
