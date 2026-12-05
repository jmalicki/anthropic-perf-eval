# Retaining native setup VLOADs for raw D5 tree-bank restoration

The captured 883-tick native tape already loads all 224 original tree words
needed to restore the two temporary D5 record banks. With tree-relative
spans `[71,183)` and `[255,367)`, exactly 28 complete setup VLOADs cover
the banks. Retaining their values gives a restore with **28 VSTOREs, 28
FLOW address updates, zero LOADs and zero ALU or VALU issues**. The checked
diagnostic uses 29 separate restore bundles. It reuses the original raw
definition of each word and needs no unmasking.

## Original definitions and lifetimes

The existing preamble writes each raw vector at its original load tick.
The [receipt](receipt.json.gz) names its issuing slot, original physical
destination, SSA operation, destination vector, available scalar aliases,
exported interval and final physical read of each lane.

| Tree-relative bank spans | Complete native VLOADs retained | Raw scratch words | Definition ticks | Last original raw read |
| --- | ---: | ---: | --- | ---: |
| `[74,186)`, `[255,367)` | 29 | 232 | 26–57 | 69 |
| `[71,183)`, `[255,367)` | 28 | 224 | 26–55 | 67 |

The original placement includes eight fringe words. The load at tree
offset 71 also covers offsets 71–73 outside the lease. The load at 183
also covers offsets 186–190 outside the lease. The aligned placement
uses starts 71 through 175 and 255 through 359, each in steps of eight.
Its first pack is LOAD `vload 609,612` at tick 26, SSA operation 183
defining `v317_v`. Its last pack is LOAD `vload 713,825` at tick 55,
SSA operation 375 defining `v797_v`.

The phase calculation counts physical scratch versions. At the read phase
a version remains live through its final reader. At the write phase a
version read for the last time that tick may give its word to a new
definition. New physical writes count during their issue phase, including
unused lanes. The calculation tracks initialized scratch addresses
individually. The exported allocation peak of 1,224 words and conservative
section peak of 1,471 measure different quantities.

| Calendar | Read-phase peak | Write-phase peak | Highest scratch address |
| --- | ---: | ---: | ---: |
| Captured native | 1,007 | 1,021 | 1,301 |
| Original placement, full packs retained | 1,239 | 1,253 | 1,533 |
| Aligned placement, full packs retained | 1,231 | 1,245 | 1,525 |
| Aligned diagnostic with stage and restore | 1,232 | 1,246 | 1,534 |

The native tape leaves addresses 1302 through 1535 untouched. The aligned
allocator moves the 28 entire vector definitions into disjoint 8-word
blocks at 1302 through 1525. A version replay checks the original read of
every lane and verifies that the changed operand remains contiguous. The
retarget changes the scratch destination of 28 original VLOADs and the
raw source operand of 224 original ALU slots. The aligned staging buffer
uses addresses 1526 through 1533 and the address temporary uses 1534.
The whole diagnostic fits in the 1,535 usable addresses above reserved
address zero.

## Lease contract and replay

A symbolic execution checks the frozen seven-word header and the local
eight-word header under the benchmark precondition of zero initial
indices. It verifies that the selected setup loads have consecutive raw
initial-memory origins. Neither bank has a possible native access at
ticks 71–738 inclusive. The original tape has no possible later read of
these banks through its last bundle. Its frame requirements still
require recovering the original tree words before return.

The [saved diagnostic](restore-tape.json.gz) inserts the 32 expanded
records after original tick 70, with bank row start
`tree_base + 71 + 7*(row & 15) + 184*(row >> 4)`. It restores the banks
after original tick 738 and before the translated tick 739. Native
scratch 5 and 6 still contain the original tree and Indices bases at
both boundaries. An independent symbolic execution of the inserted
stores verifies the exact original word for each of 224 addresses on
both headers and rules out repeated or out-of-bank writes.

The diagnostic has 1,288 active bundles. Its separately charged staging
uses 376 serialized bundles with 96 scalar LOADs, 252 FLOW operations
and 28 VSTOREs. The 29-bundle restore uses the old pointer for the store
while setting the next pointer on FLOW. Both simulators, using seeds
123 and 9241, check the record fields and every other word at lease
boundaries, complete memory at resume and finish, and final reference
Values.

The inserted staging and restore are fixed-tape diagnostics. The captured
D5 consumers keep their source tape's original locations. A production
lowering still needs to redirect those consumers, preserve dependencies
across the window, allocate the extended SSA values and reschedule the
whole program.

## Reproduce

Run from the repository with the exact pinned native tape and SSA export.
The checker validates both input hashes before tracing and writes its
outputs into a new directory. With `--diagnostic` it also writes the tape.

```sh
python -m scripts.research.native_raw_d5_restore \
  "$NATIVE_DIR/native.kernel.json" "$NATIVE_DIR/native.ssa.json" \
  --output-dir "$OUT" --diagnostic
```
