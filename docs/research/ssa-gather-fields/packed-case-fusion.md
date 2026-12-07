# Fuse a packed case result with root mixing

The [ordinary packed dispatch placement](packed-placement.md) copies two
root words in each selected case and mixes them into the input hash
later. The case can instead issue those two XORs directly against the
resident table and the already-produced hash. Using the old root-copy
plane to hold the mixed values retires eight executed scalar XORs per
group. The same case table, branch sequence and protected memory
footprint remain valid.

| Matched ordinary R14 group 31 | Cycles | ALU | VALU | LOAD | STORE | FLOW |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Original straight-line kernel | 883 | 10,471 | 5,273 | 1,655 | 95 | 861 |
| Unchanged packed dispatch | 903 | 10,523 | 5,275 | 1,659 | 95 | 864 |
| Forced case XOR | 903 | 10,515 | 5,275 | 1,659 | 95 | 864 |
| Optional case XOR | 903 | 10,515 | 5,275 | 1,659 | 95 | 864 |

The optional evaluation compares the two emitted packed arms at the
same cut, ordering by executed cycles and then by executed issue count.
It selects case XOR. There is no rescheduling or new CP-SAT result.
Both arms have 1,155 static bundles. Fusion replaces two root copies in each of 256 code bodies, and a path
visits just four of these bodies.
The net change compared with unchanged dispatch is eight executed ALUs.
The VALU floor remains 880 cycles and FLOW still requires 864. The
unchanged source slot dates leave the reduction without a cycle gain.

## Version binding and checks

The fusor finds each retained scalar XOR and its original table input
and hash operand. It requires the same physical hash version at
dispatch entry as at the original XOR and excludes scratch written by
lookup setup. For each of the four original feasible placements, at
least one old XOR destination cannot be written early. An older required
version or a retained intervening write occupies that word between the
cut and the postmix reader. The four fallbacks fit the existing dense
root plane through that later use. Moving a value changes only the
readers of its original reaching version. The reader rebind checks
that every vector operand is still an entire contiguous range.

| Source group | Cut | Old XOR destination words blocked | Later full-vector reader |
| --- | ---: | --- | ---: |
| R3 group 26 | 554 | [843, 849) | 565 |
| R3 group 27 | 580 | [417, 425) | 593 |
| R14 group 29 | 846 | [729, 737) | 858 |
| R14 group 31 | 854 | [169, 177) | 862 |

At the matched group, the hash vector at scratch [257, 265) is
committed by the VALU at tick 852. The old result [169, 177) is
overwritten by retained scalar ALUs at tick 854. The original XORs
produce its new lanes across ticks 856–860. The dense case XOR writes
[185, 193) and the FMA at tick 862 reads that range, with its original
destination and other operands. The case code checks the key-to-row
permutation and the root field at offset 2 in every leaf; the two
child copy fields and their consumers follow the unchanged packed
placement. No source clocks, group identities or register addresses are
selection rules.

The matched unchanged and forced tapes each passed five seeds on
each of the two unmodified ABI Machines. Every run compared the
entire final memory with the ordinary tape, the Values words with the
reference, and the protected frame with the entry image. The receipt
records the four placement checks and the two matched complete replay
arms. The optional result emits the same bytes as the forced arm.

## Reproduce

Use the original ordinary scheduler JSON and 883 kernel from the
[packed lookup study](packed-placement.md). The script pins their
digests and prints the [recorded receipt](packed-case-fusion-receipt.json).
Use `--forced-tape` to emit the verified instruction-list JSON.

```sh
PYTHONPATH=. python -O docs/research/ssa-gather-fields/packed_case_fusion.py \
  "$SSA" "$KERNEL" --forced-tape fused.json
```
