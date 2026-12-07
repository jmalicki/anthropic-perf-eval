# A canonical carry without the R7 bank

The complete height-10, batch-256, 16-round tape holds D3, D14 and D5 in Indices. It keeps the graded D7 staging in Tree and removes all 58 R7 bank VLOADs and 464 associated scalar STOREs. The paid tape runs in **1,300 charged cycles** on either normal input image. Its independently reallocated version runs in **900 cycles**, with the same issue counts and a binding-free lower bound of 896. Reallocating the cleaned four-bias arm reaches **897 cycles**, with a corresponding lower bound of 891. Packing the stage and reallocating that arm reaches **893 cycles**. It checks final Values, leaves the header and Tree suffix unchanged, and overwrites 511 Tree words. This is an executable Values-only research option. [Source layout and contract](README.md)

## Addresses and staging

Let `I` be the Indices base and `H=Tree−1` the D7 coordinate origin. For the native early predicates, `r=7−4b0−2b1−b2`. The original D3 address uses two independent selects and one signed FMA. Its exact values identify the same eight ranks on both headers and at both D3 visits. An affine rank cannot be obtained just by changing its constants. Making the `b2` coefficient equal across `b1` forces both old strides equal and loses the `b1` dependence. The new D3 and D14 producer uses one VSELECT and two FMAs to form `Q3+5`, where `Q3=I+8+32r`.

The existing D5 Boolean high bit chooses `−50` when set and `+120` when clear on the source. Write `n4=b4−2` for the existing signed low digit. The changed D5 uses one VSELECT and a vector addition to adjust `Q3+5` by `−21` or `−5`. It then computes `P5=Q3−16b3−8n4` in the original D5 FMA. At fixed rank the four starts are `Q3−8`, `Q3`, `Q3+8` and `Q3+16`. Across all ranks they cover the 32 aligned width-eight windows in `Indices[0..256)`. D5 reads lanes 0–2, and the D3/D14 triple occupies offsets 5–7 of the window at `Q3`. Every demanded word and physical VLOAD lies in the normal Indices array. The layout starts with 24 original D3 words and 96 original D5 words.

The scalar stage uses 120 paid scalar stores with addresses formed from the actual header base and shared block and lane offsets. The packed arm replaces the scalar triples in 21 D5-only windows with 21 VSTOREs using existing contiguous source versions. The other windows retain scalar writes. It saves 40 ALU and 42 STORE issues. The stage retires the 29 old packed table STOREs. A direct read at `Q3` into lanes 5–7 was blocked by the existing neighboring VLOAD padding and live child versions. Reading at `Q3+5` preserves the original low-lane scratch operands, and the signed D5 bias accounts for the displaced address. No backup or extra memory is added.

The optional split D14 layout puts eight additional three-word records in lanes 5–7 of the D5-only windows at block numbers 3, 4, 6, 7, 11, 12, 14 and 15. The eight records share their D5 VSTOREs as six demanded fields, with no additional payload copies, loads or stores. D14 uses its earlier signed address shape with two VSELECTs and a single FMA. The first mux reuses the actual stage address versions `I+45` and `I+109`. The second unit selects stride `−8` or `+8`. This places the three original low-lane read fields directly and leaves the D3 rank carry unchanged. The builder distinguishes R3 from D14 by D5 ancestry because their groups overlap on the issued calendar.

The graded D7 anchor is `P00=2P5+H+24−2(I+8)`. A shared pair of biases represents the `−8b5` correction and the original final FMA adds `−4b6`. The final address has the original physical meaning for the relocated D7 read and R9 observer. The optional four-bias arm folds both digits into the bias before the same scale-two FMA. Every selected group trades two FLOW issues for one VALU. All scalar and vector setup constants are charged.

## Verification and reproduce

The two headers each cover 393,316 possible raw address instances, 4,096 D3/D14, 8,192 D5 and 32,768 D7. The independent checker expands the possible addresses under each physical tape and requires every demanded word to carry the original exact origin and XOR mask or exact literal. Four concrete inputs per ABI exercise the complete machine and compare all final Values to the reference. The primary and reallocated tapes also pass all nine tests in the vendored grader.

| Physical arm | Charged cycles | ALU | VALU | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Canonical layout with explicit scalar stage | 1,300 | 10,729 | 5,318 | 1,672 | 798 | 216 |
| Same physical operations, reallocated | 900 | 10,729 | 5,318 | 1,672 | 798 | 216 |
| Remove unused setup | 1,278 | 10,669 | 5,310 | 1,663 | 777 | 216 |
| Remove unused setup and use all 32 four-bias R7 choices | 1,315 | 10,671 | 5,279 | 1,663 | 841 | 216 |
| Same cleaned four-bias operations, reallocated | 897 | 10,671 | 5,279 | 1,663 | 841 | 216 |
| Four-bias arm with packed stage | 1,254 | 10,631 | 5,279 | 1,663 | 841 | 174 |
| Same packed-stage operations, reallocated | 893 | 10,631 | 5,279 | 1,663 | 841 | 174 |
| Packed stage with split D14 and 25 four-bias groups | 1,218 | 10,629 | 5,258 | 1,664 | 859 | 172 |
| Same split D14 operations, reallocated | 895 | 10,629 | 5,258 | 1,664 | 859 | 172 |

The retiming receipt's `source_cycles` field counts all serialized bundle positions. The explicit scalar-stage tape has 1,304 positions, with four empty bundles at zero-based positions 212, 220, 284 and 289. Both simulators skip the empty bundles, so they report 1,300 charged cycles. The packed-stage and split D14 source tapes likewise have 26 empty bundles each, yielding 1,254 charged cycles from 1,280 positions and 1,218 from 1,244.

The primary tape uses 53,273 arithmetic lanes, 1,673 above the 860-cycle pooled limit. With both variants stripped of unused setup, the four-bias arm saves 246 arithmetic lanes for 64 additional FLOW issues, including its two scalar adds and one vector broadcast. It still uses 52,903 arithmetic lanes. The serialized schedules include every paid setup and overflow issue. The reallocation keeps the memory and scratch version constraints and verifies 145,633 scratch reads. The primary and palette head bounds follow from 10,729 and 10,671 ALU instructions, respectively, each released at tick one or later with capacity 12 per tick. The split D14 arm saves another 170 arithmetic lanes from the packed stage and still uses 52,693 lanes. It reaches 895 cycles after reallocation, with a free-scratch lower bound of 887. The packed stage has a free-scratch bound of 887 with the existing instruction encodings and a pooled arithmetic floor of 882. On its fixed physical binding, 10,517 ALU operations need ticks 2–877 under an 889-cycle hypothesis, which provides only 10,512 issue slots. The checked fixed-graph floor is therefore 890. [Retime receipt](canonical-retiming.json)

Run from the repository root with the project Python and the [D3/D5 exchange checkout at `fa6424c3`](https://github.com/jmalicki/anthropic-perf-eval/commit/fa6424c3). Choose a fresh output directory.

```sh
study=docs/research/graded-tree-d7
migrate=/path/to/d3-d5-exchange-checkout/docs/research/d3-d5-exchange
out=$(mktemp -d)
PYTHONPATH=. python "$study/canonical_layout.py" "$migrate" --audit "$out/addresses.json" --out "$out/canonical.json"
PYTHONPATH=. python "$study/verify_canonical_layout.py" "$out/addresses.json" "$out/canonical.json"
PYTHONPATH=. python "$study/pure_replay.py" "$out/canonical.json" --grader
PYTHONPATH=. python "$study/canonical_layout.py" "$migrate" --strip-unused --audit "$out/clean-addresses.json" --out "$out/clean.json"
PYTHONPATH=. python "$study/canonical_layout.py" "$migrate" --strip-unused --full-bias-groups 32 --audit "$out/palette-addresses.json" --out "$out/palette.json"
PYTHONPATH=. python "$study/verify_canonical_layout.py" "$out/clean-addresses.json" "$out/clean.json"
PYTHONPATH=. python "$study/verify_canonical_layout.py" "$out/palette-addresses.json" "$out/palette.json"
PYTHONPATH=. python "$study/canonical_layout.py" "$migrate" --strip-unused --full-bias-groups 32 --packed-stage --audit "$out/packed-addresses.json" --out "$out/packed.json"
PYTHONPATH=. python "$study/verify_canonical_layout.py" "$out/packed-addresses.json" "$out/packed.json"
PYTHONPATH=. python "$study/canonical_layout.py" "$migrate" --strip-unused --full-bias-groups 25 --packed-stage --split-d14 --audit "$out/d14-addresses.json" --out "$out/d14.json"
PYTHONPATH=. python "$study/verify_canonical_layout.py" "$out/d14-addresses.json" "$out/d14.json"
PYTHONPATH=. python "$study/pure_replay.py" "$out/d14.json" --grader
```

The primary compact tape SHA-256 is `f50f3873dadb5e59cb62dd78280eaf433baebc3314a1c67b8d713554b9262031`. The split D14 tape SHA-256 is `f950c7fe57c51e1bc01c82b53f6ee79056f186efa74faa0e71ff5f1935d8f695`.

Reallocate the primary tape from a checkout of [the #803 reproducer at `a57a8662`](https://github.com/jmalicki/anthropic-perf-eval/commit/a57a8662). It uses deterministic list scheduling with exact finite word overlap checks. There is no solver budget for this command. Run the replay commands back in the canonical study checkout.

```sh
# From the #803 checkout, using the absolute $out path from above.
PYTHONPATH=. python docs/research/vectorize-scalar-users/reallocate.py "$out/canonical.json" "$out/retimed.json"
PYTHONPATH=. python docs/research/vectorize-scalar-users/reallocate.py "$out/palette.json" "$out/palette-retimed.json"
PYTHONPATH=. python docs/research/vectorize-scalar-users/reallocate.py "$out/packed.json" "$out/packed-retimed.json"
PYTHONPATH=. python docs/research/vectorize-scalar-users/reallocate.py "$out/d14.json" "$out/d14-retimed.json"
# Set canonical_checkout to the absolute path of the canonical study checkout.
PYTHONPATH=.:docs/research/vectorize-scalar-users python "$canonical_checkout/$study/fixed_window.py" "$out/packed-retimed.json" "$out/packed-window.json"
# Back in the canonical study checkout.
PYTHONPATH=. python "$study/pure_replay.py" "$out/retimed.json"
PYTHONPATH=. python "$study/pure_replay.py" "$out/retimed.json" --grader
PYTHONPATH=. python "$study/pure_replay.py" "$out/palette-retimed.json"
PYTHONPATH=. python "$study/pure_replay.py" "$out/palette-retimed.json" --grader
PYTHONPATH=. python "$study/pure_replay.py" "$out/packed-retimed.json"
PYTHONPATH=. python "$study/pure_replay.py" "$out/packed-retimed.json" --grader
PYTHONPATH=. python "$study/pure_replay.py" "$out/d14-retimed.json"
PYTHONPATH=. python "$study/pure_replay.py" "$out/d14-retimed.json" --grader
```

The [signed-parent study](signed-parent.md) follows the packed result through an address-layout transformation and a first-use scheduling experiment, with a verified 886-cycle tape.
