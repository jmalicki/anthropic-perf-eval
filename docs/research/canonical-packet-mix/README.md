# Recovering strided child readouts from native SSA

The 962-cycle ordinary kernel pays 1,536 scalar add-zero copies in three
packet bands. In each starting visit, one full record VLOAD per lane supplies
its current node and two child words. The compiler copies both child columns
into contiguous vector groups before issuing the select and XOR in the
following round. There are 16 copies per group and 32 groups at each of R3,
R5, and R14. In the replayed typed 886 each corresponding copy row has zero
of these 512 adds. This is the largest gross matched family beyond the
previously priced first-visit address FMAs. The typed R6 replacement adds
other work, including 192 STORE issues and 12 LOADs in its XOR phase.

The new pack-xor-strided pass recognizes a typed VLOAD's actual scalar
aliases, the two exclusive identity packs, the vector select, and its one
XOR consumer. Its site selection derives from the operands, independent of
round and group IDs. It uses two existing native parity selectors over
overlapping scratch windows, then XORs the eight demanded child words into
the former vector result. The full-width memory operations and their
concrete reaching versions remain in the program. The pass checks totality
on both header layouts, preserves the original faulting operations, and
uses the native packet scratch checker to validate reissued producers.
A field reader after its original packet's first clobber, a full-vector
observer, or a keep-live observation disqualifies that site. The tested
late-observer mutation leaves the other three reduced sites eligible.

## Paid native outcomes

| Height 10, batch 256, rounds 16 | Cycles | Arithmetic lanes | LOAD | STORE | FLOW |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ordinary affine packet plan | 962 | 54,780 | 1,661 | 1,087 | 751 |
| Strided before the grandchild bank | 958 | 54,012 | 1,661 | 1,087 | 847 |
| Strided after the grandchild bank | 957 | 53,756 | 1,661 | 1,087 | 815 |
| After-bank strided with fused D5 copies | 953 | 53,500 | 1,661 | 1,087 | 815 |
| Same mix with a shared proved-dead sink | 950 | 53,473 | 1,658 | 1,087 | 815 |
| Dedicated R6 child bank for every group, shared sink | 1057 | 53,226 | 1,692 | 1,599 | 815 |
| Typed control | 886 | 52,859 | 1,671 | 1,279 | 844 |

The after-bank pass admits 64 out of 96 packed child mixes. It eliminates
1,024 identity adds and pays 64 additional FLOW issues. The D5 records also
supply four grandchildren per lane to the late bank stores. The last
packet of each parity may keep all four fields. Three earlier packets per
parity would lose all four, and the bank needs the saved versions. Placing
the strided pass first admits the D5 cases, but the bank then pays 768
copies to capture those live grandchildren. That buys 512 removed child
copies and adds 32 more FLOW issues, explaining the measured 958 tradeoff.

The existing pack-xor pass handles the remaining 32 D5 child sites on the
better after-bank arm. It replaces both identity packs with scalar XORs
and deletes the post-select vector XOR, retiring another 256 lanes.
The shared-sink arm reuses the proved discard window and its existing
dead-store ordering relaxation. Forcing the dedicated R6 child route at
every group adds 512 STOREs and 34 LOADs over the 950 arm, and it takes
1057 cycles. With the unshared sink that forced layout fails to allocate
a 14-word scratch window. Those measurements retain the costs of the
memory-backed alternative.

The ordinary compiler's automatic packet-band selector includes the
original copy packs, the strided option, the composed fused option, and
the shared-sink variant. It screens paid greedy schedules before spending
the caller's CP-SAT budget on one emission. It only offers the strided
choice with the ordinary optimized or explicitly FLOW-select modes.
At height 4, batch 32 and five rounds, the matched packed and forced
strided arms run at 80 and 81 greedily. The original and automatic native
search both prove 78/78 at 1.84901 deterministic units. Forced striding
returns 80/78 at 2.00008 units. Its optimum remains open.

At the same requested two-unit budget, automatic shared-sink returns
950/893 at 2.00093 deterministic units. The retained unshared variant
returns 953/894 at 2.00173. The native bounds allow its supported changes
in issue bindings. The 950 tape's 5,535 issued VALU slots give a capacity floor of 923 with
bindings fixed. Its 53,473 weighted lanes require at least 892 cycles
under scalarization alone, retaining the selected operation recipes. The
886 typed tape has 244 fewer VALUs, 1,338 more scalar ALUs, and 614 fewer
weighted lanes. These accounting floors do not transfer between alternative
native emissions.

## Reference transports and proof

The pinned 861 traces on frozen seeds 123 and 9241 bind all 256 R4 child
lanes to 64 physical VSELECTs over scratch. At R6 the 256 selected words
instead reach 32 bank VLOADs through direct D5 fields 0 or 1. The
contributing store versions come from 128 scalar STORE issues and 128
VSTORE issues. Those VSTOREs have other observed or dead lanes. The
reference receipt counts whole issues and contributing words separately.
It also checks the final partial VSELECT that selects four already-mixed
children while the other 252 terminal lanes select the child directly.
The reference has a different memory layout and frame behavior.

For native reproduction use the command in
../ordinary-layout-gap/README.md. Leave --auto-packet-band enabled for the
portfolio. For forced comparisons start with the explicit linked bank,
put affine-packet-address after coalesce-loads and pure-cse, and add
--transform pack-xor-strided immediately before or after the bank transform.
Put --transform pack-xor immediately after the strided pass for the fused
D5 arm. Keep the cleanup passes vector-constants, hash-tail-fold,
header-read, and pointer-increments last. Add --packet-grandchild-shared-sink
--relax-dead-sink-waw for the shared-sink control. Labels in the reports
refer to the original and actual native phases. The compiler receives no
historical clocks, round ordinals, or externally listed packet sites for
these options.

For the reduced comparisons use --forest-height 4 --batch-size 32 --rounds 5.
Select --shallow-packet-groups 4 --packet-layout child-first for both explicit
arms, with --transform pack-xor-strided only on the forced arm. The automatic
arm starts from the ordinary options without any explicit packet group.
Use the same two-unit native flags as the full reproduction.

The previous layout study's census.py replays all declared native pairs
on both header layouts at seeds 123 and 9241 and cross-checks physical
operands against SSA. The existing compact-child-record/induction.py
checks the full ordinary source against the reference on symbolic Tree and
Values inputs, with 531,968 path histories per ABI. The separate reference.py
in this directory replays the pinned artifacts/public-kernels/861.kernel.json
and checks the physical supplier and store versions without storing the
reference tape in this branch.
