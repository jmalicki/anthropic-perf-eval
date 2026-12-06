# Signed affine packet rows and unit carries

A packet row of rank `r` can have address `P = A + s_old·r`, where `A` is the actual runtime address of rank zero. The row at the next visit has rank `2^k·r + j` with descendant digit `j`. When `m·s_old = 2^k·s_new` modulo 2³², its address is `m·P + B + s_new·j − m·A`. The compiler divides the even part of the source stride out of the numerator before taking the modular inverse of the remaining signed odd part. Storage bases and window offsets stay in the palette.

For a raw descendant two levels below a pitch-four packet, ascending rows give `m = +1` and descending rows give `m = −1`. With raw address `B+4r+q`, the two forms are `P+(B−A+q)` and `(B+A+q)−P`. If the packet and raw gathers use the same Tree base, the ascending bias cancels it and the descending bias contains twice that base. When the packet lives in Indices and the raw gather lives in Tree, both bias palettes retain runtime base dependence.

The ordinary packet record options `reverse_rows` and `unit_carry` are off by default. Row reversal changes the mapping of every stored row, incoming anchor and direct lookup. The read footprint still starts at the lowest physical row. The order option is limited to linear records without shared, outward anchor or restored setup. Incoming single-anchor lookup is supported. A unit carry lowers the eligible outgoing FMA to one ADD or SUB. The source record can still be compiled with the original FMA.

## Ordinary independent workload

A complete height-8, batch-80, nine-round input builds D3 and D5 from the tree, uses the D5 physical address and carries it to the depth-7 raw window. The paired controls include the original packet setup, stores, loads, hash work and scratch. Both ABI layouts agree with all words outside the unobserved Indices array.

| Row order | Native carry | Cycles | LOAD | STORE | FLOW | VALU | ALU | Peak scratch |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Ascending | FMA | 263 | 398 | 29 | 82 | 1,292 | 876 | 555 |
| Ascending | ADD | 263 | 398 | 29 | 82 | 1,292 | 876 | 555 |
| Descending | FMA | 263 | 397 | 29 | 82 | 1,293 | 877 | 563 |
| Descending | SUB | 263 | 397 | 29 | 82 | 1,292 | 877 | 559 |

The descending whole-kernel export admits ten native unit-FMA alternatives. The matched runs use one worker and seed zero, a cap of two deterministic units, original constant encodings fixed to LOAD and VALU shifting disabled. Each completes and physically replays on both ABIs.

| Descending scheduler choice | Incumbent / bound | SUB choices | Consumed deterministic units |
| --- | ---: | ---: | ---: |
| Original | 263 / 216 | 0 | 2.070007 |
| Forced | 263 / 216 | 10 | 2.131105 |
| Open | 263 / 216 | 0 | 2.118579 |

The algebra proves the unit operation, and the reduced comparisons establish physical feasibility with its actual producer. The scheduler bounds leave the reduced makespans open. The tests additionally check the same signed operation after a real incoming single-anchor lookup.

## Full graded composition

The ordinary signed R5 relative-record recipe and single incoming R7 anchor also compile with a descending Tree-resident pitch-four D7. The existing region-aware carry keeps the R9 raw-window origin correct. This graded layout changes 511 Tree words, writes the final pad back unchanged, and preserves the header. Native dataflow and reference Values agree on both ABIs.

| R9 full suffix palette groups | Cycles | Arithmetic lanes | LOAD | FLOW | STORE | Peak scratch |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 887 | 52,891 | 1,669 | 813 | 116 | 1,251 |
| 32 | 887 | 52,645 | 1,670 | 877 | 116 | 1,247 |

With all 32 suffix palettes, each R9 pointer is one SUB of the exact R7 vector, with no new bank reload. The full reproducer checks every R7 and R9 address against independent traversal on four seeds per ABI. This composition still computes R7 from the stored anchor and has a different memory contract from the independent reduced workload.

## What the 861 bank supplies

In four frozen-ABI runs of the digest-pinned reference, each of the 256 items reads R6's node from the exact memory word later overwritten by its R7 packet pointer. All 32 pointer VLOADs supply that exact scratch version both to R7's direct gather and to R9's subtraction. R7 and R8 consume the same individual gathered packet. The held pointer lives 29–154 cycles between the pointer reload and R9 subtraction in those runs.

The reference uses `A = Tree + 507` and descending pitch four at R7. Its R9 raw window starts three words before the desired node, so the subtraction palette is `2·Tree + 1015 + q`. For frozen Tree base 7, this gives `1029+q`. The reference's node and physical pointer formulas are checked lane by lane.

The selected word comes from D5 descriptor fields 5, 3, 6 and 4 for ordinary right-bit pairs (0,0), (0,1), (1,0) and (1,1), respectively. The two eight-word banks start at Index+11 and Index+27. Each seed has 128 final scalar STORE writers and 128 final VSTORE writers. The latter use a shifted scratch view starting at field 3 or 5, and the desired payload lands in lane 0 or 1. The other store lanes participate in intermediate overwrites. Counting distinct issues that touch a bank word between its R6 read and R7 reload gives 472–487 writes in the four observed executions.

This identifies a single representation that serves both address consumers. The independent native workload prices its own ordinary stored table. The reference's two-bank producer additionally needs a checked source view, destination lease and last-writer ordering for its overwritten lanes. Those costs remain part of any comparison with that implementation.

## Reproduce

```sh
study=docs/research/signed-packet-rows
python "$study/prove.py"
PYTHONPATH="$NATIVE:." python "$study/full.py" "$OUT/full-narrow" --full-bias-groups 0
PYTHONPATH="$NATIVE:." python "$study/full.py" "$OUT/full-palette"
PYTHONPATH="$NATIVE:." python -m pytest -q tests/test_packet_records.py -k signed_stride
PYTHONPATH="$NATIVE:." python "$study/native.py" greedy "$OUT/asc-fma" --ascending
PYTHONPATH="$NATIVE:." python "$study/native.py" greedy "$OUT/asc-add" --ascending --unit
PYTHONPATH="$NATIVE:." python "$study/native.py" greedy "$OUT/desc-fma"
PYTHONPATH="$NATIVE:." python "$study/native.py" greedy "$OUT/desc-sub" --unit
PYTHONPATH="$NATIVE:." python "$study/native.py" export "$OUT/choice" --offer
PYTHONPATH=packages/cpsat_lab:. python docs/research/boolean-digit-choice/compare.py "$OUT/choice" --budget 2
for arm in original forced open; do
  PYTHONPATH="$NATIVE:." python "$study/native.py" replay "$OUT/choice/$arm" --offer
done
for seed in 1 67 123 9241; do
  PYTHONPATH=. python "$study/trace861.py" "$TAPE861" --seed "$seed" > "$OUT/trace-861-$seed.json"
done
```

[Native and sampled reference receipts](receipt.json) · [Pinned local public tape procedure](../public-kernels/README.md)
