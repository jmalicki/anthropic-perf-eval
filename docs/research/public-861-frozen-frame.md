# Timed frame repair for public 861

The pinned, branching 861 donor runs in **912 cycles** with frozen7
whole-frame preservation. Eight counted bundles save early losses and
43 appended bundles finish recovery. The witness passed the strict
vendored correctness and speed tests and 132 stronger-frame replays.
The witness reaches the **912-cycle minimum for its fixed backup and
gather graph**. The best whole-program repair time stays open.

| Donor | Protected words written | Framed cycles | Added cycles |
|---|---:|---:|---:|
| 880 control at `7f4dd417` | 256 | 888 | 8 |
| [864 reversible repair] | 518 | 903 | 39 |
| 861 timed repair | 518 | 912 | 51 |

The 861 and 864 tests allow arbitrary initial contents in all 256
disposable index words. The 880 control uses the four original
zero-index words specified in its study. All three preserve the
header and tree and check all 256 final values.

## Feasibility and source selection

The [finite target certificate] identifies 829 singleton epochs and
32 case epochs. Every case family has 64 certified two-bundle arms.
The interpreter runs each arm through both bundles before joining,
which retains correlations over a case's internal read-from order.
It overapproximates combinations across successive families. Each
definite memory write covers the intersection of the alternatives,
including the common part of vector stores whose bases vary. The
screen proves in-bounds memory and defined arithmetic for the frozen7
header and arbitrary unsigned input words. All 518 protected
destinations in `[0,518)` are definitely written. The donor has no
initial index reads. It leaves just one physical scratch word and 88
index words untouched.

Of the 511 tree originals, 445 have an exact raw or constant-XOR
representation at exit. The memory and scratch sets contain 437 and
17 distinct originals respectively, with nine in both. At the first
spare LOAD slot, epoch 842, only 29 originals lack a recognized copy.
The other 37 losses occur later. Thirteen VLOADs take expiring memory
copies in the same bundles as native overwriting VSTOREs, using the
native constant address registers. One additional scratch copy
captures an expiring representation. The repair also directly uses
17 exact native scratch versions at exit. The seven header literals
come from the fixed ABI. Copy sources and their times are derived from
the instructions by provenance and address analysis.

The prefix captures the 29 early losses with eight scalar or vector
loads and packs only those obligations into four spill windows
starting at an untouched index interval. It uses a helper at
certified unreachable PCs and returns directly to native PC 1.
Native PC 0 retains its other operations, and its original
`add_imm` executes in the helper before the return. All original case
addresses, computed indirect targets, and the common suffix remain
in place. Body instructions are added only in singleton epochs.

## Placement and the fixed-graph bound

[Frame placement] accepts exact representation alternatives,
times, source effects, donor engine occupancy, scratch liveness,
and protected-memory access epochs. Its capture model selects shared
reads with engine capacity and availability constraints. Its issue
model selects equivalent encodings per operation, including LOAD or
FLOW literal materialization, and checks the release, deadline,
per-engine capacity, residency and physical destination conflicts.
Dependence edges distinguish results read after commit from last
reads that can coissue with an overwriting store. The donor-specific
pass supplies the semantic representation proof and checks the
placed program independently.

For the selected packed entry graph, CP-SAT rules out four through
seven helper bundles. There are four VSTOREs, each fed through a
literal, a LOAD and a gather, which also excludes a shorter helper.
The eight-bundle witness includes the return. The selected aligned
suffix graph has 103 mandatory data LOADs. Their release times
include the earliest generation of their physical pointers. Accounting
for the donor's remaining LOAD vacancies at epoch 859 forces at least
41 additional bundles even if all other repair work is free.
CP-SAT rejects suffix horizons of 34, 41 and 42 bundles, allowing
literal issue through either LOAD or FLOW. The 43-bundle witness reaches
the resulting bound, and CP-SAT independently finds this horizon
feasible. These bounds cover the selected capture windows,
physical bindings and pointer-generation graph.

| Additional slots in the measured 912 witness | Entry helper | Coissued | Suffix |
|---|---:|---:|---:|
| ALU | 29 | 20 | 416 |
| VALU | 0 | 12 | 114 |
| LOAD | 14 | 35 | 82 |
| STORE | 4 | 0 | 65 |
| FLOW | 8 | 7 | 0 |

The entry helper's FLOW tally includes the relocated native
`add_imm` and the return jump. The ingress jump replaces the native
FLOW in its original counted bundle.

## Verification and reproduction

The verifier checks every repair scratch write against future donor
liveness and simultaneous donor writes. It checks that prefix spill
addresses are outside all donor accesses and that restores follow
the last donor access to the destination and wait for any repair
loads of the old contents. Every index load follows a definitely
executed initialization of that word. Reinterpreting the complete
patched program in the certified epoch family proves exact protected
entry tags and bounds for every memory operation. Concrete replay
checks the allowed PC layers, full frame and frozen reference
outputs. It uses 66 seeds with standard memory and with all
256 initial index words perturbed.

Use the existing capture verified against the public archive manifest
and a Python environment with the repository dependencies.

```sh
python -m scripts.research.public_861_frame "$CAPTURE_861" \
  --emit artifacts/861-framed.kernel.json
sh scripts/check_upstream.sh --strict --kernel artifacts/861-framed.kernel.json
python -m scripts.research.public_861_frame "$CAPTURE_861" \
  --target-suffix 42 --seconds 18 --seeds 0
python -m pytest -q tests/test_frame_placement.py
```

[864 reversible repair]: public-864-frozen-frame.md
[finite target certificate]: ../studies/public-861-target-domains.md
[Frame placement]: ../../scripts/research/frame_placement.py
