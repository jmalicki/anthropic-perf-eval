# How much of the R7 successor can an earlier packet carry?

The public 861 selects one of four D5 fields through a bank. The reloaded
word addresses the R7 VLOAD and reaches the R9 address subtraction through
arithmetic. The native dual16 887 computes the exact R7 start with an FMA and
also carries that same scratch version to the R9 address producer.

Two fixed-tree benchmark inputs cover all 512 settings of D6 prefix, R6
branch and R7/R8 branch suffix. At each of the 256 matched pairs, the actual
D5 read starts at the same address, all eight loaded words agree, and the
D6 prefix and selected child agree. Switching only the R6 branch among
those coordinates changes the actual R7 start by −4 in the 861 and +4 in
the 887. It changes the actual R9 start by +4 in both. The R7/R8 branch
suffix stays fixed in this comparison.

Consequently, an early exact pointer formed from the D5 record, D6 prefix
or selected D6 child requires additional path information. Carrying only
the aligned half loses information even if the downstream layout and suffix
are fixed. Carrying both possible starts supplies the alternatives, and
their eventual reader still needs the R6 decision.

## Reduced state witness

Let `h5` be the ordinary 32-bit R5 hash output and `u` the selected D6 node.
The next right bit is the low bit of `hash(h5 XOR u)`. The experiment
inverts the published hash stages to make pairs of ordinary initial Values.
It finds one pair for each bit position 1 through 31. Each pair has the
same D5 read, all eight D5 words, D6 child and later R7/R8 suffix. Their
`h5` words differ in exactly the named bit. Both original physical
programs choose different R7 and R9 starts on every pair.

This gives a counterexample for every fixed raw-bit subset that omits a
non-branch bit of `h5`, even if that subset receives the other 30 bits and
the held packet inputs for free. The branch bit of `h5` is already fixed
by the D6 prefix. Computed summaries of `h5` and `u` have a different input
contract.

## Paired read with the existing LOAD calendar

All 64 pairs of prospective R7 records have one existing, in-bounds
eight-word VLOAD window that covers their six demanded fields. This
alternative can use the staged words already present in these tapes, so
the experiment grants no additional setup stores. It gives each early
VLOAD its paired start for free and checks the six reaching word values
at each candidate issue tick. R7 root selection, the R8 children and
the exact R9 carry remain obligations at the cut. The existing paid
sibling study gives its original/paired cut optima as 23/31, including
assembly and downstream selection. [Paid sibling and R9 control](../r7-sibling-carrier/README.md)

The two port-control inputs mix eight distinct D6 prefixes and all eight
low-bit/suffix combinations in every SIMD group. Release all 256 original
R7 VLOAD slots. Keep every other load and every memory writer at its
original executed tick. Grant free scratch and field repacking. Each
item needs one ingress by the bundle that issues its actual final R6
hash XOR. The first bound grants even the high decision as soon as D5
loads. The second uses the actual R5 hash-ready date. The third removes
all other LOAD demand under that second release rule.

| Original calendar | Starts after D5 | Starts after R5 hash | After R5 hash with other LOADs free |
|---|---:|---:|---:|
| Public 861, frozen7 | 219 / 256 | 211 / 256 | 255 / 256 |
| Native 887, frozen7 and local8 | 241 / 256 | 224 / 256 | 256 / 256 |

The bipartite assignment and its Hall witness give both sides of each
maximum. In the native after-D5 control, 16 items have only one available
slot, at tick 112, so at least 15 items miss the proposed early-read
boundary. In the donor after-R5 control with the two LOAD slots free on
every tick, item 7 still has no qualifying issue date. Its R6 hash XOR
issues at tick 100. The original staging VSTORE writes the six needed
words at tick 114, making them readable at tick 115.

The fixed-calendar result applies to one paid VLOAD per item and the
existing staging dates. Sharing a read across items, changing staging
or moving the hash and competing loads changes that instance. The
native result with free LOAD slots establishes room for a different
calendar at this relaxation, before pricing routing and scratch.

## Verification and reproduction

The checker matched all 256 late pairs and all 31 single-bit controls in
the frozen 861, plus both ABI layouts of the native 887. All five full
inputs per tape produce the independent reference Values. The native
outputs preserve the entire original header and Tree. The frozen donor
changes 518 words in that frame on each audited input. Its staged word
budget therefore comes from a different ownership contract. The existing
[donor setup census](../reference-pointer-supply/README.md) identifies
64 of its 128 candidate pointers as simultaneous staging VSTORE bases.
The [region-aware carry](../region-aware-packet-carry/README.md),
[signed D5 handoff](../../studies/signed-d5-handoff.md) and
[dead-padding elimination](../dead-packet-store-lanes/README.md) change
physical addresses, consumers and setup costs through separate mechanisms.

Run from the repository root with the pinned public tape in a local
cache. The [receipt](receipt.json) records input digests, the specific
bit witnesses, executed issue counts and the deficient clock sets.

```sh
PYTHONPATH=. python docs/research/r7-upstream-successor/audit.py \
  "$TAPE861" --output "$OUT/r7-successor.json"
```
