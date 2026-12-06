# Charging a packet coordinate through two later rounds

The width-four layout produces a complete 883-cycle tape on the original compiled input. It changes R9's 64 vector multiply-adds into 32 additions and 32 subtractions, with the original R9 raw LOADs and subsequent R10 route. The 32 middle operations lose their nonunit address multiplier. The other 32 already had coefficient minus one and could have used subtraction independently of storage layout.

| Engine | Original | Fused | Difference |
|---|---:|---:|---:|
| ALU | 10,471 | 10,485 | +14 |
| VALU | 5,273 | 5,275 | +2 |
| LOAD | 1,655 | 1,655 | 0 |
| STORE | 95 | 134 | +39 |
| FLOW | 861 | 861 | 0 |

The first 32 D5 packets occupy four words each starting at tree offset 31. The 128 D7 records occupy four words each starting at the slab. A D7 VLOAD begins five words before the selected record, consuming root and children in lanes 5–7. For the first two records this reads into the end of the protected tree. Only padding lanes can see these tree words. The separate D3 and D5 restores and the reusable D7 scratch banks are included in the tape. The eight complete runs use the unmodified Machines on both header layouts, testing seeds 1, 67, 123 and 9241. Each checks the original header and tree, and every final Values word against the reference. Initial Indices are zero and the contract is values-only.

## Native arithmetic

Write `T` for the tree base, `B=T+2047` for the slab base and `P5=T+31+4r` for D5 record r. The first native R7 VSELECT chooses between `1930−3T−8` and `1930−3T`. The middle and low FMAs form `P7=4P5+(1930−3T−8h5)−4l6`. This is `B+4u−5`, the start for D7 row `u=4r+3−2h5−l6`. Each predicate is the original lazy-hash bit.

The D9 raw node is read in lane 7. The new pointer is `P9=P7−1535−2h7−l8`. The new high VSELECT supplies −1537 or −1535. An ordinary addition applies the D7 pointer and a subtraction applies the low digit. R9 uses its original 32 FLOW issue slots. The coordinate choice cancels the previous nonunit multiplier because four physical words per D7 record equal the heap stride to a grandchild two levels down. In general, if the parent and successor record strides are s and t, the two-level address slope is 4t/s on represented records. Offset, orientation, legal reads, operand construction and memory lifetime must all accompany the stride choice.

The isolated R9 calibration removes five scalar setup operations and two broadcasts. The fused experiment reuses setup capacity for new R7 biases, includes the D5 and D7 producer costs, and increases total arithmetic work by 30 lanes. The resulting schedule has the same cycle count as its source. A different retiming or an improvement in optimal makespan is unverified.

## Public carry and alternate original-width lowerings

On three traces of the pinned seven-word 861 image, the public R9 VLOAD takes the raw node from lane 3. For D7 heap node j its address is a subtraction. The left operand is `1029+2b7+b8` using the true branch parities. The right operand is `1022−4j`, carried from a D5 field through a scalar STORE or VSTORE and a bank VLOAD. All 256 left operands together use 32 outer and 64 inner VSELECT issues on each trace. Half of the 1,024 leaf operand occurrences come from reloads. The other half come from earlier VSELECTs. These are observed source slots and operand occurrences; an incremental replacement must account for shared uses. Transplanting all 96 carry VSELECTs to the native schedule in place of its 32 would give 925 FLOW issues for 883 ticks before other changes.

The separate two-issue enumeration applies to the original three-word D5 and D7 representation. The target is `4A5+33−3B−6h−3l`. Its permitted inputs are A5, the two independent Boolean digits and arbitrary uniform literal constants. The permitted operations are add, subtract, XOR, AND, OR, multiply-add and conditional selection on h or l. All input address residues modulo eight occur in the native table. No expression of at most two instructions matches all 32 truth-table rows for either header, even when an intermediate is reused in multiple operands. This scoped exclusion does not apply to extra precomputed operands or other instruction semantics.

## Replay

From the repository root, set `archive` to the original directory containing the pinned native kernel and SSA export. Set `public` to the frozen 861 tape reconstructed with the normal public archive tool. The native fused replay needs the width-four producer and D7 readout builder. Each driver prints the recorded measurements separately.

```sh
d=docs/research/ordinary-packet-coordinates
PYTHONPATH=.:docs/research/d7-edge-readout python "$d/fused.py" "$archive"
PYTHONPATH=. python "$d/stride_four.py" "$archive"
PYTHONPATH=. python "$d/public_ports.py" "$public"
python "$d/two_issue.py"
```

The fused instruction SHA-256 is `3fa8ef6bee61d7e8bd8f219ec0edef5f0a2fd11d26fea48d61d4fa35ce600dbc`. Only the isolated calibration supplies an adapted D7 coordinate at R9. The fused replay obtains all pointers and memory contents from instructions in the tape.
