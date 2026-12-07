# Rebase the raw R9 window from the compact D7 pointer

The paid 885-cycle compact compiler arm already performs the affine rebase.
Its D7 VLOAD starts at `I + 120 + 3r`, where `I` is the runtime Indices base
and `r` is the seven-bit ordinary rank. The three actual fields come from
Tree offsets `255+2r`, `256+2r` and `127+r`, each XOR-encoded with
`0xb55a4f09`. The fields carry payloads. The pointer itself carries the
rank because the record rows are linear.

Let `T` be the runtime Tree base. The lazy branch bits `b7` and `b8` are one
on left. The following identity holds with 32-bit wrapping arithmetic:

```text
c = 4 * inverse_mod_2^32(3) = 0xaaaaaaac
P9 = c * P7 + (T + 507 - c * (I + 120)) - 2*b7 - b8
```

The physical R9 VLOAD reads the raw node in lane seven. The induction checker
verifies the actual D7 record, encoding and raw R9 start against this formula
on all 512 histories per lane and both headers. At a fixed D7 pointer, the
four possible late decisions require four distinct biases. The hash low bit
already differs between inputs 0 and 1. With independently supplied full-word
D7 and D8 nodes, one can select either hash input at each step by choosing
the node XOR operand, so the D7 pointer cannot determine either late bit.

In the existing lowering, either one VSELECT on b7 and two FMAs compute this
address, or three VSELECTs choose the four complete biases and one FMA applies
the rebase. A tree of at most two VSELECTs with precomputed bias leaves has at
most three distinct leaves. Consequently it cannot supply all four biases to a
single FMA in this lowering. The result leaves broader classes open, such as
an already available two-bit digit and richer consumers of the raw window.

Removing the scale by requiring unit pointer translation would require a
four-word pitch: changing the D7 rank by one changes the raw R9 start by
four at fixed late decisions. Three useful fields at that pitch span at
least 511 words. Holding both smaller tables in the same static lease would
then require at least 631 words against 512. Moving or reclaiming a table
could change that result, but unit translation would still need to account
for the two independent late bits. The tested full-bias port keeps the
504-word layout and its actual encoded payloads.

## What the R9 increase includes

R9's tree-access VALU count grows from 32 to 102. The 32 raw hash-input
normalization XORs appear in both sources. The 70 additional issues are 64
address FMAs and six shared round-tagged operations. The compact D7 records
remove the previous R8 gather and its outgoing raw carry, so the whole raw
address chain has a different footprint.

| R7–R9 outside the hash bodies | Banked 886 | Compact 885 |
| --- | ---: | ---: |
| VALU | 357 | 296 |
| ALU | 553 | 777 |
| FLOW | 192 | 160 |
| Arithmetic lanes | 3,409 | 3,145 |

Those rows exclude setup, which grows from 345 to 664 source ALU operations
and from 65 to 97 VLOADs when the compact packets move the D7/D8 nodes into
their own table. The raw R9 representation adds no D9 staging. Changing to
an XOR-encoded D9 table would have to supply up to 512 additional words while
preserving the existing packet lease and protected frame. It would remove a
normalization already shared with the banked baseline.

## Ordinary compiler controls

The compiler's existing full-bias flag transfers one address FMA per group to
two additional FLOW issues. The first candidate uses sixteen groups because
the original 885-cycle arm issues 850 FLOW. With the production transform menu
the parallel mux pass folded all sixteen full biases back to two FMAs and one
FLOW apiece. It left setup changes and measured 887. A second matched
comparison disables that pass in both arms. Its own narrow control uses 866
FLOW, so eight groups use sixteen of the resulting
19 free FLOW slots at 885. The group prefix is a deterministic selection. These
controls do not search site subsets or establish an optimal schedule.

| Parallel mux pass | R9 groups requested full | R9 address FMA / VSELECT | Full arithmetic lanes | LOAD | FLOW | STORE | Cycles |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Enabled | 0 | 64 / 32 | 52,737 | 1,656 | 850 | 95 | 885 |
| Enabled | 16 | 64 / 32 | 52,755 | 1,658 | 850 | 95 | 887 |
| Disabled | 0 | 64 / 32 | 52,674 | 1,656 | 866 | 95 | 885 |
| Disabled | 8 | 56 / 48 | 52,630 | 1,658 | 882 | 95 | 892 |
| Disabled | 16 | 48 / 64 | 52,566 | 1,658 | 898 | 95 | 944 |

The pass-disabled eight-group arm removes 44 physical arithmetic lanes
compared with its matched control. Its physical issue mix shifts toward VALU,
from 5,283 to 5,323. At six slots per cycle that fixed issue mix has an 888
cycle capacity floor, although reallocation may change the physical mix.
The sixteen-group arm cannot fit in 885 from FLOW work alone. Neither changes
the incumbent makespan. The pass-disabled narrow control preserves 885 and
removes 63 arithmetic lanes relative to the paid original. These are
deterministic greedy compilations. No wall-clock solver limit was used.

Each arm passes original-source dataflow checking, the protected frame and two
physical samples on each header. The [receipt](raw-r9-receipt.json) pins the
kernels and source exports and records the full-output induction checks.

```sh
python docs/research/compact-child-record/build.py /tmp/r9-original --direct
python docs/research/compact-child-record/build.py /tmp/r9-folded --direct --r9-full-bias 16
python docs/research/compact-child-record/build.py /tmp/r9-narrow --direct --preserve-bias-selects
python docs/research/compact-child-record/build.py /tmp/r9-eight --direct --preserve-bias-selects --r9-full-bias 8
python docs/research/compact-child-record/build.py /tmp/r9-sixteen --direct --preserve-bias-selects --r9-full-bias 16
python docs/research/compact-child-record/induction.py /tmp/r9-eight/ssa.json --compact --check-raw-r9
```
