# Seven-field D5 staging with a four-word D7 slab

The grade-shaped h10/b256/r16 producer holds its original D7 setup in a
four-word-stride slab and relocates expanded D5 records into Tree. Each
D5 tuple contains the three existing masked fields and four absolute D7
addresses ordered by the two native left-is-one path bits. Field
`3+q` contains `slab+16*r+7-4*q`. This is the address of the VLOAD
starting five words before D7 record `4*r+3-q`.

| Staged records | Tree range | Latest original raw read |
| --- | --- | ---: |
| D3, first four | [7, 23) | 24 |
| D3, last four | [31, 47) | 27 |
| D5, first sixteen | [47, 159) | 36 |
| D5, last sixteen | [271, 383) | 61 |
| Temporary bank backing | [159, 175) | 41 |

The contiguous 224-word D5 proposal at Tree [31, 255) conflicts with
original raw setup. The earliest full aligned 224-word raw-backed
Tree span is [255, 479), whose last raw read is tick 88. D5 starts at
tick 71. On either ABI, source seed 0 already requests D5 row 27 on
that first tick. Its contiguous candidate would overwrite Tree
[220, 227) before the original reads at ticks 74 and 76.

The chosen D3 address increases by twelve at the split. The native D5
multiplier 28/3 in wrapping 32-bit arithmetic translates that increase
into the required 112-word D5 gap. The shared D3 seed values and the
exclusive branch inputs of its first two groups encode the new geometry.
Both split address paths keep the original group issue shape.

The producer keeps all 34 original raw VLOAD packs for the two D3
spans, two D5 spans, and bank. It schedules 32 Tree setup VSTOREs at
original ticks 28–61, 64 slab setup VSTOREs at ticks 44–103, and 34
restores at ticks 739–863. The patch checks each address version and each
required payload version before composition. The existing 63 source
setup stores are removed.

All 128 field addresses are synthesized by a 17-bundle prefix after the
original header load. This costs 132 ALU, 3 VALU, 7 LOAD, and 1 FLOW
issues. One additional ALU in an empty native tick-8 slot computes the
shared D5 bias. The 17-bundle prefix and all issues are included in the
900-bundle producer tape. Exact recoloring moves the temporary virtual
operands from a span of 1,864 words into 1,439 words.

```sh
python -m scripts.research.native_d5_seven_fields PATH_TO_ARCHIVE
python -m scripts.research.native_d5_seven_fields PATH_TO_ARCHIVE --verify-prefix
```

The prefix verification runs the original and recolored producers on
both unchanged ISA simulators and four seeds each. It checks every D3
and D5 record in memory before its first read. Then it compares all 56
actual D3 and 32 actual D5 packet reads through original tick 103 in
each trial, including the selected address and all seven D5 fields.
This verification stops before the first R7 gather. The D7 and bank
consumer changes are required for complete execution and frame replay.

## A coordinate that shares native store-address definitions

The aligned arm lays out each D7 row as unused, root, left, right and
moves its VLOAD start from five to four words before the row. Loaded
payload lanes remain 5–7. The new absolute D5 field address is
`slab+16*r+8-4*q`. All 64 D7 setup-store bases occur in that address
set. Both ABI censuses identify the same scalar source definitions.
They finish issuing by original tick 54, including the final slab+504
address. The other 64 fields are the selected base minus four.

The transform first extends the source definitions as logical versions.
Several original scratch homes have already been reused by tick 54.
The physical packer then gives each reused scalar one home as both a
D5 data field and a D7 STORE address. The staged tape passes the checked
address and payload versions for all STOREs. The routine retains no
separate copy of those 64 values and removes the original layout's 24
separate slab-address lifetime extensions.

There are four setup bundles after the header and six midpoint bundles
after original tick 54. Those bundles carry 66 ALU, three VALU, and
seven LOAD issues, plus ten existing setup VSTOREs assigned to their
open slots. Compared with the first producer, this removes 66 ALU,
one FLOW, and seven inserted bundles with the same total STORE count.
The staged tape recolors to 1,448 words in 893 bundles. The independent
prologue executes both ABI Machines and checks all 128 shifted D7
payload triples as well as every D5 field and sampled gather.

```sh
python -m scripts.research.native_d5_seven_fields PATH_TO_ARCHIVE --aligned --verify-prefix
```
