# Relocating whole vector tables in compiler SSA

A restored three-field packet can use a disjoint `tree_resident` window.
The existing compiler emits either the original source-band placement or the
relocated placement from the same packet descriptor and benchmark dimensions.
The option uses `tree_resident_restore: true` under the frame-preserving
contract. Each placement has its own address, memory dependency and scratch
allocation model.

For a table with `P` rows, setup reads the original `3*P` heap words
starting at `Tree + P - 1` for either placement. On the
original arm those VLOADs serve as snapshots as well as payload. A disjoint
arm reads the original payload and additionally snapshots the destination once
per eight-word store. The destination address is shared by the snapshot,
stage and restore. Memory dependency construction orders every staging write
before the covering reads, and every restore after readers of that version.

The mirrored lookup starts row `j` at `Tree + placement + 3*j`.
Changing the placement shifts all rows by one displacement. The existing
affine carry to a later packet subtracts the old row base when computing the
new bias, so the destination of that carry is unchanged. The final full
VLOAD window extends five words beyond the last staged row. The compiler
bounds the entire access within Tree, checks actual emitted observers
against every written block on both ABIs, including absolute header accesses,
and audits all uses of the loaded packet.
Scalar readers may observe the three staged fields. Whole packet readers
must be the non-tail demanded select, whose two operands from each packet
are its first two fields. Scratch views of trailing words are rejected.

The checked native fixture is the height-9, 256-lane, 9-round D3/D5/D7
packet build. Its original D3 table uses Tree+7 and its alternate uses
Tree+600 in the unused depth-9 band. Both schedule through the normal
compiler and replay values and the protected frame on both benchmark
header layouts. The D3 table still has three setup and three restore
stores. The disjoint placement pays three additional vector snapshots.

The refusal cases include the original packet window at Tree+30, a
destination at Tree+384 that overlaps later packet source loads, an
out-of-range full VLOAD window at Tree+1000, and any trailing-word read that
could distinguish the alternate.

| Native workload | Original cycles / bound | Forced relocated cycles / bound | Open placement |
| --- | ---: | ---: | ---: |
| Height 9, 256 lanes, 9 rounds | 635 / 563 | 634 / 563 | Tree+600 |
| Height 6, 16 lanes, 5 rounds | 76 / 76 | 76 / 76 | Tree+7 (tie) |

The open caller runs two independent CP-SAT models and picks the shorter
verified incumbent, keeping the original on ties. Both arms use one
worker and seed 0. The full-batch nine-round runs consumed 1.093695 and 1.094692
deterministic units against a budget of 1 per fixed arm and 2 for the open
comparison. The two reduced layouts both proved optimal, consuming 1.054766 and
0.933383 units against a budget of 2 per fixed arm and 4 for the comparison.
Each bound applies to its own emitted program. The earlier branch found
79/75 on the reduced relocated layout at the same requested budget. The full-batch nine-round relocated
tape adds three LOADs, replaces two VALU issues with 16 ALU issues, and
preserves FLOW and STORE counts. Both full-batch nine-round incumbents came from the
ordinary compiler hint under the matched budgets.

The temporal SSA comparison proved equality of all 304 observed words
on each header layout. The observed set includes the output Values and
every written word outside the Indices workspace. Each arm also passed
physical dataflow checking and three machine replays per ABI.

In the solver slot, run the matched comparison with
`PYTHONPATH=. python docs/research/native-lease/compare_vector_tables.py <new-output-dir>`.
Pass `--reduced` to run the smaller independent workload. The full-batch nine-round
temporal check uses
`python -m verification.ssa_equivalence <output-dir>/tree-7.json <output-dir>/tree-600.json --temporal-memory --values-only --shape 9 256 9 --samples 4 --node-budget 4000`.

Run the full-compiler checks with
`pytest -q tests/test_tree_resident_records.py -k 'restored_tree_record_retains_frame or relocated_tree_record_refuses_conflicting'`.
The Rust test `relocated_packet_checks_scalar_and_full_vector_tail_reads`
also covers scalar and whole-vector violations of the padding rule.
