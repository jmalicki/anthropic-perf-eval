# Scratch cost of retaining the D6 vector selects

The 912-cycle physical input has 256 packet reads sending their fourth field to the R7 base bank. Backward lane demand partitions these reads into 64 D6 vector selects. Each select consumes field 0 and field 1 of four packets on alternate operand lanes. Each quartet loads its packets in increasing lane order. The receipt identifies every load and selection by physical slot.

Suppose the four-field R7 alternative keeps this D6 operation and both late fields 5 and 6 must still be available after it. For each quartet we enumerate the relative bases of its two D6 arm vectors. A packet that supplies either child word directly must begin at that arm's lane minus the field offset. A packet matching neither destination is granted private scratch. Beyond a relative separation of 20 words, the arms and their possible packet footprints are disjoint. For each placement we charge a word moved when a later eight-word read overwrites it, a child misses its D6 operand lane, or a late pointer overlaps a simultaneously demanded child. Independent arbitrary payload contents require distinct child destinations. We grant free unlimited scratch, early transport of fields 3–4 and all inter-quartet scheduling.

Every quartet requires at least six word moves, or **384 words** across 32 groups. Six suffice locally by keeping the packet at the last active lane and copying the other three pairs into the preceding positions. This is a word-transport bound. A different D6 operation or memory transport changes the resource charge.

The physical input issues 10,515 ALU and 5,212 VALU operations. Deleting 64 R7 FMAs and moving the 384 words with scalar arithmetic leaves 52,083 arithmetic lanes, requiring at least 869 cycles at 60 lanes per cycle. Keeping both D6 selects per group and adding three shared address selects per group raises FLOW from 875 to **971**. Even granting the first select free leaves 939. Replacing the 256 single-base writes with 256 wide writes and 512 scalar repairs raises STORE from 372 to 884 before the extra table setup. The studied four-field table stages 40 vector stores compared with 20 for the single-base layout. Sink leases, noncommuting overlaps, stage operand setup and the scheduling of those transfers still need to be paid in any executable. These are substitution counts; the 912 source is the only executable measured here.

Run the script from the repository root against the physical 912 tape produced by the literal-port control. It verifies the instruction digest and emits the complete slot receipt.

```sh
PYTHONPATH=. python docs/research/graded-tree-d7/product-lease/paired_capture_cut.py "$out/912.json"
```
