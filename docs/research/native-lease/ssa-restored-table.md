# Restored table candidates in SSA

The selected 883-cycle compiler archive has an actual two-deep packet lineage. The round-6
`DemandedPacketSelect` reads a pair of fields from each round-5 VLOAD. Round 7 reads the
corresponding D7 record at an address derived from the same D5 row and two subsequent branch
bits. `reduce_packet_lineage.py` walks the emitted operand graph and the actual packet
lane aliases. Across 65,536 evaluations, it checks all 256 lanes, all assignments to the
seven Boolean cut values, and both header ABIs. The D5 row is at input-slab offset
`24 + 3*r`. The D7 pointer field for child `q = 2*b5 + b6` is the slab address plus
`120 + 3*(4*r + 3 - q)`. The Boolean cuts overapproximate reachable paths. The script
checks the starting addresses and demanded-lane lineage. The original versions of memory
words come from the separate frame proof.

## Restoration and stage boundary

The normal memory contract's per-word XOR proof can follow a fixed load from a different
memory location. The version is the last exact aliasing write before that load. Entry words
carry distinct region and offset identities. An uncertain or malformed write in the history
prevents certification, so equal contents in concrete samples never establish the relation.
A live original VLOAD used by a restore is a separate producer strategy under the same
checker. This implementation covers fixed locations and scalar mask operands as used in
the prototype. More involved alias normalization and reverse-lane packing need separate
proofs.

A test-scoped two-row candidate takes layout and backing proposals. It identifies consecutive
scalar selects with one predicate and existing values, places the two candidate row payloads
in the tree, selects one row address, and loads its fields together. The original instruction
stream remains an independent candidate. All original memory extents and footprint
annotations are rechecked, and the prototype rejects faults, observation boundaries, and
unproved accesses. Both row payloads are initialized before the packet reload in the SSA
memory order. Restore stores from existing versions are checked by the same frame-preserving
contract and scheduled by the standard memory dependency pass.

For the two independent candidate pairs, native CP-SAT used one worker, seed 0, and 0.25
deterministic units per arm. Values are incumbent / lower bound.

| Fixture | Original | Forced restored table |
| --- | ---: | ---: |
| Two arbitrary scalar fields | 15 / 15 | 18 / 18 |
| Two seven-field rows with masked values and pointers | 53 / 53 | 64 / 58 |

The native lowered tape for each arm matched complete baseline memory and reference
fixture outputs on both ABIs. The seven-field forced arm reached its deterministic limit;
the other three were optimal. The ordinary greedy path gave 15 to 20 and 53 to 66 cycles,
respectively. These are small controlled comparisons with all staging and restores charged.

## Packet consumer selection

The overlapping scratch layout used by `DemandedPacketSelect` preserves the first two
fields of each child-first packet. Fields 3–6 can be lost before the late bits are
available. The scheduler test `solve_packet_lineage_original_forced_and_open` uses both
demanded parities and the derived D7 address function. It offers arithmetic or an explicit
field selection using four early copies per lane and the ordinary packet scratch edges.
The reduced input starts at the same already populated two-row interface for both choices.
Its synthetic output block lies beyond the conservative address hull of the full-width
D7 reads, which keeps those reads independent of output stores.
The opening experiment compares consumer choices in a single native model. The time needed
to place or restore the table belongs to the separate producer and whole-program tests.

The one-worker, seed-0 comparison used 0.75 deterministic units per arm. All three
reached 22 / 22 and replayed complete physical memory under both header ABIs. Forced
field reuse issued 32 early pointer-lane copies. Original and open issued zero, and the
open result selected arithmetic. Consumed deterministic units were 0.003133, 0.183867,
and 0.057223 for original, forced, and open, respectively.

The full-size 32-row table geometry and address relation are source-certified, while
these scheduling results are for a two-row cut. The four freely available pointer
fields assumed by a purely algebraic rewrite would omit a real scratch obligation.
The model prices that obligation on the ordinary backend.

## Reproduction

Use the native feature build in a build slot. In the solver slot run the ignored
`solve_original_and_forced_programs` and
`solve_packet_lineage_original_forced_and_open` tests with output enabled. The
`restored_table` and `memory_contract` filters run the normal checks without a solver.
Run the source reducer on `native.ssa.json` from the original expanded 883-cycle
archive, SHA-256 `84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b`.
