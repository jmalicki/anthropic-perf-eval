# Ordering only the observed lanes of a VLOAD

The opt-in `--transform observed-vload-lanes` refines memory dependencies before
scheduling. A physical VLOAD retains its complete memory footprint and its
ordinary instruction. The dependency pass can omit a RAW or WAR edge if a
separate proof shows that the store cannot affect any demanded load lane.
STORE-to-STORE edges still follow the selected store ordering policy.

The proof propagates demands backward through a unique producer-before-consumer
SSA graph. Scalar aliases name individual packet words. Lane-wise operations
propagate only the relevant result lanes, and a head demanded-packet select
reads columns 0 and 1 for each demanded packet output. The tail form reads
columns 6 and 7. Addresses of all memory accesses are demanded even when their
data results are unused. The proof includes declared live-outs and keep-live
values, conservatively demands every operand at unfamiliar or potentially
trapping operations, and refuses traced or dynamic-control programs. The
native lane-wise self-comparison idiom yields an all-ones vector irrespective
of its scalar scratch base.

The pass also verifies the machine word produced by each scalar and vector
constant recipe and every named supplier before using those values in
address bounds. The first named scalar supplier and every later tag must
agree with the source word. Vector menus with extra encodings retain
conservative ordering. Programs with structural choices that can introduce
new readers after the dependency pass also keep conservative ordering.
This includes offered parallel-mux and cursor-mask alternatives, and
scheduling modes that can offer rematerialization under scratch pressure.
A CP-SAT configuration without a late reader-changing choice can still
refine an independently proved dead lane.

The normal memory contract checks and complete declared footprints are kept.
Independent address bounds must also establish each participating full
hardware access on both ABI layouts. The proof refuses a possible write to
the Header because it could invalidate the runtime array bases. An individual
VLOAD with an unproved physical window keeps its original dependencies.
Ranges are compared relative to the index base using the union over both
layouts. The pass applies to whole benchmark kernels, with the ordinary
bundled read-before-write rule and existing scratch-ordering constraints.

## Native D7 and the R9 bank

The ordinary native source has 1,538 VLOADs with proved partial demand and
95 proved STORE spans. Its 256 D7 VLOADs physically reach Input
`[120,509)`. Their only observed lanes are 0, 1 and 2, which reach
Input `[120,504)`. The candidate R9 bank is Input `[504,512)`.

The selected proof drops 1,024 potential conflict pairs and removes 1,016
retained edges. These are 768 setup STORE-to-tree-access RAW edges and
248 R7 VLOAD-to-final-bank-store WAR edges. The other eight conflicts
were already implied by data flow. The final Values bank STORE therefore
has zero R7 WAR edges after refinement. Sampled physical R7 overreads
into the bank still occur and remain within the input image. They reach
only undemanded trailing lanes.

Both modes emit the identical 883-bundle tape
`4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b`.
The physical simulator checks preserve the full original Header and
Tree and match every final Values word for seeds 123 and 9241 on
both ABIs. The last bank retains its observable initial Values load
and final output store. A future R9/R10 bank alternative can use the
released R7 ordering capacity within that lifetime. It still needs a
legal scratch packing and bank schedule. [R9 bank cost and physical fragment](https://github.com/jmalicki/anthropic-perf-eval/pull/744)

The reduced fixture uses a VLOAD followed by a lane-wise XOR. It
removes both RAW and WAR orderings against a STORE that touches only
an undemanded lane. The same edges remain when that lane is observed.
The test lowers the original and refined schedules and compares the
complete memory image on both ABI layouts. Additional controls retain
all live-out lanes and refuse a VLOAD whose last physical lanes are
outside the memory image.

```sh
./scripts/test.sh rust-shallow observed_loads -- --nocapture
PYTHONPATH=. python docs/research/observed-vload-lanes/measure.py /tmp/observed-loads
```
