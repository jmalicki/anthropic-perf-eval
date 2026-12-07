# Memory-backed broadcasts on the 889-cycle calendar

One broadcast in [the full 889-cycle tape](../dual16-anchor-supply/README.md) can use the existing restored Tree+7 bank. Eight scalar STOREs at ticks 126–129 fill the bank from scratch word 432 using addresses already present on both ABIs. A new VLOAD bundle before original tick 130 writes the broadcast's original destination, scratch word 65. Its first reader is at original tick 134. The preceding source definition still issues at tick 5. The original final restore remains in place. This executable variant saves eight arithmetic lanes, spends one additional LOAD and eight STOREs, and runs in 890 cycles.

The fixed-calendar matcher follows each broadcast's source version, destination scratch writes and first readers. It tries every permissible reload date and matches the eight writes to the available STORE slots with separately proved address registers on both headers. The original demand masks and definite writes constrain the bank lease through its restore.

| Source tape | Broadcasts | First free LOAD tick | Latest safe reload | Individual sites with eight existing addresses and safe leases if the reload gets a slot |
| --- | ---: | ---: | ---: | ---: |
| Native dual16 at 887 | 37 | 781 | 184 | 0 |
| R7 anchor supply at 889 | 37 | 777 | 184 | 5 |

The five 889 sites have reload dates in ticks 130–132. Their original first readers are at ticks 134, 134, 140, 135 and 135. None of those reload dates intersects a freed LOAD slot in either [R7 retirement count](../dual16-anchor-retirement/README.md). The two freed LOAD slots at tick 126 precede the first readers. Under the count that retains STOREs, lane i of both Tree+7 and Tree+71 is overwritten at tick 118+i. Both STORE slots are occupied at ticks 118–125. Those overwrites prevent staging either bank for a reload at tick 126 even if earlier LOAD observers are ignored.

## Two broadcasts under the R7 oracle

The whole-frame retirement in the R7 oracle removes the obstructing stores and the final restores for these banks. Reusing the surviving original scratch address versions provides one of eight lane addresses for either bank by tick 126. We paid for seven offsets from the retained Tree+7 base at FLOW ticks 80–84, 87 and 88. The offsets occupy dead scratch words 306–312. The original backup VLOAD at tick 22 remains live, and we restored its raw VSTORE at tick 870. No surviving original demanded read of this bank follows the backup.

The first eight STOREs feed a VLOAD at tick 104 for the broadcast originally writing scratch 697 at tick 131. The second eight feed a VLOAD at tick 126 for the broadcast originally writing scratch 137 at tick 129. The early reloads preserve every surviving original scratch reader and writer in their respective destination windows. Both reloads use existing holes in the conditional calendar.

| Tape | Cycles | ALU | VALU | LOAD | STORE | FLOW | Arithmetic lanes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Native 889 | 889 | 10,518 | 5,192 | 1,720 | 621 | 860 | 52,054 |
| Native with one memory broadcast | 890 | 10,518 | 5,191 | 1,721 | 629 | 860 | 52,046 |
| R7 oracle after retirement | 889 | 10,508 | 5,148 | 1,658 | 148 | 812 | 51,692 |
| R7 oracle with two memory broadcasts | 889 | 10,508 | 5,146 | 1,660 | 165 | 819 | 51,676 |

The conditional witness requires the 32 exact supplied R7 vectors at their original issue dates. Its pooled arithmetic budget still needs **76 fewer lanes before paying for the new R7 supplier**, since 860 cycles hold 51,600 lanes. Its seven FLOW setup slots and restored VSTORE are charged. The D7 common-address staging experiment targets a different memory bank. Combining its savings with these measured changes requires a joint placement and replay.

The executable witness passes the full reference Values and protected frame on both ABIs over four seeds. The conditional witness additionally matches the complete original memory under the original R7 injections. Abstract execution verifies the bank addresses, both uniform reloads and the protected memory restore on both headers.

Run from the repository root with the project Python and assertions enabled. The optional argument writes both exact instruction lists to a fresh directory. The conditional tape uses the same injections as the retirement verifier.

```sh
PYTHONPATH=. python docs/research/memory-broadcast-calendar/verify.py
PYTHONPATH=. python docs/research/memory-broadcast-calendar/verify.py --write-tapes "$OUT"
```

[Exact counts, witness clocks and frame receipts](receipt.json)
