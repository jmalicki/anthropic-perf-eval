# Put the exact R7 pointer in a paired sibling payload

The ordinary compiler already supports several forms of pointer carry.
Its signed joint D7/D9 descriptor keeps an exact D7 displacement for D9
and reached 889 cycles in the native compiler. The related separate
D5/D7 compiler incumbent runs at 884. A raw-tree direct anchor also
improves the matched eight-round native arm from 481 to 468; its
16-round continuation takes 978 against 969. A prepared two-row native
fixture with protected backing already lets CP-SAT choose between
arithmetic and one, two or four pointer fields. Its one-field arm
wins 37 cycles against 38, paying two LOADs and four STOREs beyond
arithmetic. [Joint descriptor](../../studies/native-joint-packet-carry.md) ·
[Raw-tree anchor](../raw-tree-descendant-anchors.md) ·
[Guarded producer/consumer choice](../native-lease/compressed-pointer-choice.md)

The later five-field, two-anchor variant stages D7 at stride four and
uses the D5 fields `[left,right,root,P00,P10]`. Its best pooled 887-cycle
tape is a physical result from a task-generated producer and ordinary
scratch-aware rescheduling. The address audit finds 32 native R7
FMAs with exact reaching uses: eight vector loads with only lanes
5–7 demanded, and a whole-vector addition that carries the exact
pointer into R9. The eight source runs verified all 256 R7 addresses
each. They reached 63 or 64 distinct aligned D7 packs, with each live
pack still reaching from one original setup VSTORE under both ABIs.
[Five-field producer](https://github.com/jmalicki/anthropic-perf-eval/pull/695) ·
[Pooled witness](https://github.com/jmalicki/anthropic-perf-eval/pull/699) ·
[Loaded pointer paths](https://github.com/jmalicki/anthropic-perf-eval/pull/723) ·
[Arithmetic frontier](https://github.com/jmalicki/anthropic-perf-eval/pull/735)

## Change the carried value

Let `H` be the selected high anchor, equal to one existing D7 setup
VSTORE base, and let `b` be the late low bit. The old R7 address is
`P=H-4*b`. It reads node and children at `P+5..P+7`.
A single VLOAD at `H` covers both triples. Offsets 1–3 supply the
triple when `b=1`; offsets 5–7 supply it when `b=0`.
Recoloring the two dead staging words at offsets 0 and 4 to `H-4`
and `H` lets each alternative carry its own exact downstream address.

The guarded body chooses all four fields together. It then consumes
the selected root in R7, the selected pair in the R8 child choice,
and the selected pointer in the R9 palette addition. The following
R10 FMA consumes the same R9 value as before. The changed pointer
source therefore reaches both late observers without another address
FMA or an ABI-specific intercept. The original table and all its
staged writers are available before use. The fixture charges explicitly
forming and packing the two pointer fields and the six original data
lanes into each VSTORE. The dead tail lanes of the shifted scratch
operands never reach an observer and replay initializes them with
independent arbitrary words.

## Matched lowerings

The fixture uses one vector containing all eight combinations of two
D5 rows and two branch bits. For each ABI and seed, replay captures all
eight words of each source D5 record at Tree+320 and Tree+370 from an
actual VLOAD of the committed packet. It also captures all eight words
of each of the first four D7 producer VSTORE payloads and checks their
versions at the paired reads. The two D5 roots are heap words 31 and
32; the eight D7 roots are 127 through 134, with the original masked
contents and field order checked before binding the cut. Those words
use mask `0xb55a4f09`. The receipt pins each per-input payload digest.
The cut supplies the captured records and producer vectors. Hash
states, predicates and the later palette inputs are independent
fixture values. Every arm issues the D5 gathers,
anchor assembly, root/child mixing through R8, D7 pack stores, and
R9/R10 coordinate outputs. The frame starts at that cut. Both arms
leave the supplied protected records intact, and only the paired arms
replace the named padding words in disposable Indices. Allocation
uses fixed nonoverlapping scratch ranges in the fixture; no claim is
made that these added live ranges fit the full native schedule.

| CP-SAT arm | Objective / bound | ALU | VALU | LOAD | STORE | FLOW | Pooled lanes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Original address | 23 / 23 | 48 | 7 | 17 | 10 | 20 | 104 |
| Paired, predicate broadcast | 31 / 31 | 88 | 12 | 17 | 10 | 28 | 184 |
| Paired, four scalar predicate copies | 31 / 31 | 120 | 4 | 17 | 10 | 28 | 152 |
| Open, chooses original | 23 / 23 | 48 | 7 | 17 | 10 | 20 | 104 |

All four arms are OPTIMAL on the fixture, with one worker, seed 0 and
0.4 requested deterministic units per arm. Every lowered schedule
passed four complete memory replays per ABI, including the six output
vectors, permitted padding and the protected frame. The fixture uses
one static group choice. It has neither a fixed clock taken from a
whole kernel nor a whole-kernel timing claim.

The cheaper paired arm adds 48 arithmetic lanes and eight FLOW. Even
giving away all four repacked producer vectors, 32 scalar operations
in this fixture, leaves a 16-lane increase. In the full dual16 source
the address stride broadcast is shared, so a single replacement has
less retirement credit than the cut. The full tape already uses 860
FLOW and 52,120 arithmetic lanes. Replacing the tested address family
with this paired readout cannot close the 860 arithmetic gap. This
price applies to the two implemented selectors and does not rule out
other table geometries or a shared multi-result selection.

The existing loaded-address-field rule requires exclusive memory-address
consumers. In this tape the R9 addition is a second consumer of every
R7 pointer vector. A production candidate needs both a version proof
for the carried pointer and a lowering that binds its arithmetic users
through scalar lanes or an assembled vector. The paid comparison shows
that rebinding alone cannot justify this representation. A useful third
arm would need to share the pointer selection with already-paid
root/child readout or remove other boundary work. [Existing reuse rule](../loaded-address-field/README.md)

The [ancestor packet experiment](ancestor-packet.md) follows a third representation through the R9 and R10 consumers. The [optimality gap experiment](proof-gap.md) shows how to price the two physical implementations and close the open model's gap.

## Reproduce

The archive is the native dual16 witness from revision
`6d4b4e7116dc9e7c8386f8d114a0f5ce900fc435`. No external reference
tape serves as source input. The executable checks the ordered list
digest before tracing the full source and running the related cut.

```sh
git show 6d4b4e7116dc9e7c8386f8d114a0f5ce900fc435:docs/research/interleaved-pooled-retiming/dual16-887.json.gz > "$DUAL16"
PYTHONPATH=. python -m scripts.build_slot run --slot S --who r7-sibling-carrier \
  --purpose 'Matched sibling carrier choices' --minutes 2 -- \
  python -O docs/research/r7-sibling-carrier/study.py "$DUAL16"
```

[Recorded result](receipt.json)
