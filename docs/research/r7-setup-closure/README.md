# Private R7 setup and sparse vector writes

A generic word-version pass removes two sparse broadcasts from the
verified dual16 tape. The tape still takes **887 cycles**, spends the
same LOAD, STORE and FLOW slots, and saves **14 arithmetic lanes**.
It passes complete paired memory replay, reference Values and the
protected frame on four seeds per ABI.

| Full dual16 tape | Cycles | ALU | VALU | LOAD | STORE | FLOW | Arithmetic lanes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | 887 | 10,496 | 5,203 | 1,715 | 541 | 860 | 52,120 |
| Sparse writes | 887 | 10,490 | 5,202 | 1,715 | 541 | 860 | 52,106 |

## Sparse lowering

The input has 37 executed broadcasts. Two have a single reaching
scratch lane, even though one of those lanes feeds two VSTOREs.
Their old scalar input versions are available in the overlapping
date range. Every admissible ALU tick is initially occupied. The
pass packs eight already-coissued XORs into one VALU at tick 28.
It moves a pre-existing FMA from tick 28 to the slot vacated by a
retired broadcast at tick 26. The two scalar identity ORs then
coissue at tick 28. The retained STOREs see their original payload
and address versions. No extra scratch words are required.

The transformation finds dead lanes from actual physical readers,
constructs dates for scalar issues from old-value and overwrite
ordering, and searches for compatible coissued scalar runs. It checks
every retained read against its original scratch version, including
reads by the packed XORs, the moved FMA and memory instructions.
Inputs are restricted to the modeled straight-line ISA. Core-ID,
trace and debug effects are rejected before planning.
The input contains one additional partial vector AND. Its candidate
ticks 101–104 have full ALU occupancy and no matching eight-lane pack.
The pass preserves that issue.

An independent five-cycle program has an eight-lane XOR, four other
scalar issues occupying the same ALU bundle, and a broadcast with
one stored output word. The pass packs the XOR and narrows the
broadcast. Arithmetic work falls from 20 to 13 lanes. Both versions
take five cycles and produce exactly the independently expected
memory on eight runs. The input and witness have no tree-record or
benchmark timing rules.

## R7 and setup limit

The whole-tape audit follows all 32 final R7 address FMAs to their
eight R7 VLOADs and their exact R9 arithmetic observers. Sixteen
groups take their high anchor from a VSELECT of two bank reloads.
Sixteen use a second FMA on one anchor. The private shared setup is
the two broadcasts of `-4` and `-8` and their literal LOADs.
The [receipt](receipt.json) also lists every observed broadcast
value and every immediate consumer role on the native and 861
tapes across two frozen inputs. The 861 has six broadcasts. The
native hash coefficients, cached tree root values, shallow biases
and R9/R10 palette inputs reach other consumers, so they do not
retire merely by replacing the R7 path.

| Conditional oracle, with existing branch inputs retained | Arithmetic lanes retired | FLOW slots retired | LOAD slots retired |
| --- | ---: | ---: | ---: |
| Free exact P7, retaining existing data-memory operations | 400 | 16 | 2 |
| Also remove otherwise unused anchor reloads | 400 | 16 | 50 |
| Also grant all observed anchor-bank supplier stores | 416 | 32 | 53 |

The first row retires 384 address lanes and 16 broadcast lanes.
The last row additionally grants all 384 observed supplier STOREs.
One supplier lane also reaches a non-anchor reader on each sampled
path, so that row overcredits disappearance of the setup. It adds
the eight-lane bank spacing broadcast and its vector addition.
A replacement that can actually retire the anchor reloads has more
LOAD room than the five slots originally free at 860. The oracle grants the new address representation, its LOADs and its
scratch residency for free. Even combining its broadest 416-lane
credit with the disjoint measured 14-lane reduction leaves **90
arithmetic lanes over the 860 budget**. This concerns the verified
native antecedent graph with its current observers.

The direct 861-style four-pointer alternative also fails with the
existing D5 load windows. The native rows at Tree+15 and Tree+20 each
need three distinct tree fields and four distinct pointer choices.
The observed source packets prove the two parent identities and
disjoint anchor address sets. Their two eight-word windows have only
13 positions for the 14 independent fields. This excludes any
permutation within those windows, not only the original field order.
An independent interval-matching control accepts two seven-field
records at offsets 0 and 6. A full producer would need different
D5 load geometry or an additional read port.

## Reproduce

Use the checked-in dual16 tape and the pinned 861 capture. The command
regenerates the receipt with both complete physical replays. An
optional fresh `--output-tape` path writes the transformed instruction
list. No external compiler or solver is required.

```sh
PYTHONPATH=. python -O docs/research/r7-setup-closure/study_setup.py \
  docs/research/interleaved-pooled-retiming/dual16-887.json.gz "$TAPE861"
```
