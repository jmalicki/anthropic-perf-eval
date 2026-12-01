# Frozen-calendar test for the public 880 even packet

The nine-operation round-4 group-0 even packet is the donor used in the
matched compact comparison at `138a2f19` and the reviewed compiler study at
`258a1450`. Both compiler menus reached 4 isolated cycles at full issue
capacity. The compact exact donor took 5. The context test reuses the pinned
archive and the same nine selected slots. It uses the full tape to recover
the interface of those slots, including reads before the region and after
its last bundle.

The two anchors bound the candidate to issue cycles **37–51** inclusive.
The first solve fixes every selected operation to its original issue cycle.
The second allows the same physical instructions to move within their
scratch dependencies, store epochs, and neighboring issue reservations.
Both solves are optimal at a span of 15 bundles, with the same witness.

| Selected work | Native issue cycles |
| --- | --- |
| Four packet VLOADs | 37, 38, 39, 40 |
| Four root XORs | 38, 39, 40, 41 |
| One VSELECT writing the four live child lanes | 51 |

The donor's four pointer words are committed at the end of cycle 36 and
the four parent-state words at the end of cycle 34. All eight physical
predicate lanes read by the VSELECT come from a VALU issued at 50. The
compiler interface uses the even lanes, established as Boolean by tracing
the lane-wise AND mask back to a vector comparison of a register with
itself.

The table gives the per-word output slack around the original write.
It reflects the physical port's outside readers and writers within the
anchors. Internal dependencies, memory ordering, and issue capacity can
reduce this slack further.

| Scratch word | Native write | First outside read of new value | Anchored write issue window | Earlier / later slack |
| ---: | ---: | ---: | --- | --- |
| 894 | 38 | 42 | 38–41 | 0 / 3 |
| 896 | 39 | 42 | 37–41 | 2 / 2 |
| 898 | 40 | 42 | 40–41 | 0 / 1 |
| 900 | 41 | 42 | 40–41 | 1 / 0 |
| 914, 916, 918, 920 | 51 | 52 | 51 | 0 / 0 each |

The pointer ports at 570, 572, 574 and 576 have a port read window of
37–51. The selected loads originally read them at 37, 38, 39 and 40.
The state ports at 750, 752, 754 and 756 have candidate read windows of
37–51, 37–42, 37–42 and 37–42. The first three donor state versions
are overwritten by the selected loads at 38, 39 and 40, which are also
the last cycles at which the native donor can read those versions.
The fourth donor state version lasts through 42. Predicate ports 16,
18, 20 and 22 have a candidate read window of exactly 51 in the anchors.

Reads in a write's own bundle consume the old word. The four outside
ALUs at cycle 51 that read the old even child words remain entitled to
those values. The ALUs at 52 read the new words and require the child
writes to issue by 51. The eight listed outputs account for every
selected scratch version read by an outside instruction. The native solve still models all physical
writes, including the VSELECT's odd lanes and the full VLOAD widths.

The frozen outside calendar leaves one LOAD per cycle at 37–40, one
ALU per cycle at 38–41, and one FLOW at 51. It leaves zero VALU and
STORE slots. These are all the free slots in the anchor window.

| Timing solve | Packet loads with scalar mux choices | Choices inferred from scalar SSA |
| --- | --- | --- |
| Native reservations and capacities | Infeasible | Infeasible |
| All outside reservations waived, native capacities | Infeasible | Infeasible |
| Native reservations, FLOW capacity raised to four | Four selects at 51 | Infeasible |
| Reservations waived, FLOW capacity raised to four | Four selects at 51 | Four selects at 51 |

Each child needs its predicate starting at 51 and has a latest write
issue of 51. A scalar FLOW select can do that in one cycle, with capacity
for one child. The arithmetic mux still needs a multiply and a dependent
add after the predicate becomes available. The direct scalar-load form
also needs an address computation and a dependent load. The donor uses
one VSELECT for all four children. The four-FLOW control with native
reservations exposes a second conflict in the inferred menu. Four free
LOAD slots force
all four packet forms, and their four fixed-word copies add ALU work to
the four root XORs that already use all four available early ALUs.

The scratch audit excludes the fixed ports, every outside read or write
in the window, and outside values living through the window to later
readers. It finds 583 words free for the entire window and 533 possible
bases for a single contiguous eight-word load there. Those bases can
overlap. The exact donor uses the original scratch placements and keeps
all outside physical dependencies. The candidate timing model grants
unconstrained placement for temporaries.

The donor establishes an eight-word read at each original pointer and
issue cycle. The timing model offers those eight-word spans to packet
forms and scalar offsets within them to direct forms. There are 30
outside stores during the window. The donor movement model prevents
loads crossing any of their commits, with same-bundle loads seeing
pre-store memory. The candidate timing model relaxes store order and
does not assert that those spans remain equivalent at different cycles.
Even with those scratch and memory relaxations, neither scalar menu
has a feasible splice.

## Synthesized vector replacement

The vector lowering pairs predicate and destination words and finds
every full-width view where corresponding words have the same lane
offset. It takes the packet fields and boundary ports as inputs.
It synthesizes the packet scratch bases and the VSELECT operands, with
no donor scratch destination supplied for the VLOADs. The view layout
requires compatible offsets across the two select arms, and CP-SAT
accounts for the physical packet-write overlaps, root and child
dependencies, and frozen issue capacities.

The demanded offsets 1, 3, 5, and 7 would place the destination at
913–920. An outside ALU writes word 913 at 51, so that full-width
destination is illegal. Offsets 0, 2, 4, and 6 place the destination
at 914–921 and the predicate at 16–23. The solver puts the four
VLOADs at scratch bases **961, 963, 965, and 967**, using 14 distinct
words protected from outside liveness. The two full-width VSELECT
sources begin at 962 and 961. The four packet reads stay at cycles
37–40, preserving their original pointer versions and store epochs.
Each root XOR follows its load by one cycle, and the last packet's
children are ready at cycle 41. The predicate becomes readable at 51.
The VSELECT issues at 51 and commits before the new child values are
read at 52.

The independent physical check rescans the substituted full tape. It
checks full operand bounds, same-bundle write collisions and capacity.
It verifies that the four roots and four children read their expected
pointer, state, predicate, and packet versions, and checks all 146,836
outside scratch reads for the original producer or its proved
replacement. Induction over the bundles also preserves memory. The
outside memory instructions are unchanged and get the same scratch
operands. The new VLOADs read the same full spans at the same
pre-commit instant as the donor. Dead select lanes cannot affect an
outside read. The 32 full frozen replays compare the entire final memory
image and all 256 values against the reference traversal. All runs
execute 880 cycles, and the replacement matches the donor's 15-bundle
span. This measures a legal reinserted region at the original timing.

The lowering supports direct contiguous or strided views. Its search
requires packet temps to fit in scratch that is free for the whole
window, keeps memory operations at their original issue cycles, and
reports a reason when it cannot bind a view. More general packing,
predicate adapters, and movement across memory epochs are outside
this search.

## Reproduce

Use the verified local capture from the [public archive instructions](public-kernels/README.md).

```sh
uv run python -m scripts.research.frozen_packet_splice --kernel artifacts/public-kernels/880.kernel.json --cases 32
uv run pytest -q tests/test_frozen_packet_splice.py
```

The JSON contains per-version input producers, releases, outside
readers and deadlines, exact issue reservations, and CP-SAT statuses.
`FrozenRegion` takes a straight-line tape, selected slot references,
and explicit anchors. It rejects control transfers and ambiguous
same-bundle writes. The packet ABI binding is specific to this fixture.
The schedulers accept absolute port bounds and outside issue reservations
independently of that binding.
