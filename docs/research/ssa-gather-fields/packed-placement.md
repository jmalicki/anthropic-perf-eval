# Packed dispatch on the ordinary scratch calendar

One ordinary R14 lookup can execute through a resident table and four
paired indirect jumps without moving the surviving native issues. The
physical trial takes **903 cycles**, compared with **883** for the original.
The full final memory matches the original on both supported ABIs and all
five seeds tested per ABI. Each run also independently checks the 256
reference Values words and the protected frame.

| Executed slots | Original | Dispatch placement |
| --- | ---: | ---: |
| ALU | 10,471 | 10,523 |
| VALU | 5,273 | 5,275 |
| LOAD | 1,655 | 1,659 |
| STORE | 95 | 95 |
| FLOW | 861 | 864 |

The [eligibility checker](packed-lookup.md) finds 64 ordinary groups.
All 64 reuse at least one scratch address across their original 24
observable packet fields. Writing the whole result to its original
addresses at once therefore loses at least one field. The placement
uses three dense planes and rebinds the old lane-wise XOR operands.
One dense child VSELECT replaces the two half-selects. It executes at
the earlier original half-select, after checking that both old slots
read the same predicate lane versions. Its output reuses the left
plane. The other parity of each replaced half-select has no physical
readers in the tested candidates.

## Fixed-calendar placement

The checker binds all 18,355 physical slots to their archived operation
identities and follows the scratch version reaching each slot, including
keys produced by split scalar shifts. For each eligible group it tries
cuts from the latest table or key producer through the earliest output
use. A cut must see all three old key vectors, word for word. The
allocator keeps each remaining scratch write and read through its
required physical interval. It then places contiguous table, plane,
target and key ranges in the remaining space. It can release an address
producer only when all readers of all its written words are in the
removed region. Each removed VLOAD has physical demand mask 7. Each
rebound root and child XOR is checked against its original reaching
producer.

Four groups have a cut and first-fit placement, two on each visit. For
the other 60, every allowed cut sees at least one key lane already
overwritten. These refusals apply to a single cut with keys in their old
homes. Saving predicates early, rolling key formation, redistributing
scratch or moving original work can change the result.

The emitted candidate, selected by greatest retired-slot count and then
earliest cut, is R14 group 31 at original cut 854. The table's three
ordinary Indices stores finish at ticks 30, 31 and 31. They are the only
writers of the table words under either ABI. The paid setup loads the
pointer at header word 5 and issues VLOADs at Indices offsets 0, 8 and
16. Each key vector is already released at the cut, as follows.

| Input or leased range | Original scratch words | Original timing |
| --- | --- | --- |
| First Boolean vector | [913, 921) | Written at 831 |
| Second Boolean vector | [433, 441) | Written at 842 |
| Third Boolean vector | [1, 9) | Written at 853 |
| Resident table | [319, 343) | Used inside dispatch |
| Root plane | [185, 193) | Read through 860 |
| Left plane and child result | [193, 201) | Read through 873 |
| Right plane | [265, 273) | Read at 871 |
| Pair state and targets | [369, 389) | Used inside dispatch |

Chronological key bits form `4*b0+2*b1+b2`. Each case picks
row `7-key` and copies its **left, right, node** fields into those
three planes. The dense select picks left when the original predicate is
true. The root and child XORs still execute in their original bundles.
The exclusive address cover retires three VSELECTs and one address FMA,
and the replacement also retires eight packet VLOADs and two child
half-selects. The retained tape uses the original bundle order and
contents apart from these listed edits and scalar XOR operand rebinding.

The insertion adds five executed setup bundles and 15 executed dispatch
bundles. The four 64-way case families expand the image from 883 to
1,155 bundles, while only one case in each family executes per path.
The trial uses the same 1,536-word scratch capacity. It is a
fixed-calendar lowering experiment. It supplies a starting program and
verified placement for a separate regional CP-SAT scheduler, and gives
no bound on alternate instructions. Even with all issue ordering removed,
the trial needs at least 880 cycles from 5,275 VALU issues at six per
cycle, compared with the original VALU floor of 879. FLOW alone imposes
864 cycles for the trial. Retiming this fixed issue mix cannot reach 860.
This bound does not carry across different encoder arms or instruction
selection. The separate key release at tick 853 governs the demonstrated
late fixed cut, rather than the count-based floor.

## Reproduce

Use the ordinary native SSA and matching 883 kernel from the
[shared-anchor study](../r14-anchor-carrier/README.md). The checker pins
both files before parsing. It prints the [recorded receipt](packed-placement-receipt.json),
including the tape digest, overwritten-key census, scratch placements,
issue counts and both ABI replays. An optional output path writes the
emitted instruction list after those replays pass.

```sh
PYTHONPATH=. python -O docs/research/ssa-gather-fields/packed_placement.py \
  "$SSA" "$KERNEL" --output-tape trial.json
```

The [stored payload forwarding comparison](packed-forwarding.md) places four
of these regions on one tape, extends the original SSA payload lifetimes, and
checks the remaining arithmetic budget across all 64 eligible lookups.
