# Restored Tree packets in canonical SSA

The opt-in `--transform snapshot-table` route replaces one row of eight
consecutive live scalar selects sharing a predicate. The true and false
operands must already be lanes of two complete SSA vectors in lane order.
The original scalar route remains available by omitting the transform.

The rewrite snapshots two disjoint in-bounds Tree packets, stages the
existing vector operands, selects their address once, and loads the selected
packet. Two stores then restore the exact saved vectors. It creates three
vector loads and four vector stores. One pointer select replaces the eight
scalar selects. The second packet address also needs scalar arithmetic.
The scratch allocator assigns both saved vectors and the result through the
ordinary pipeline.

The pass checks the active memory contract and proves original addresses
against the Tree windows on both layouts. Each generated access advertises
its exact block or the pair of possible selected blocks. The ordinary
dependency pass orders the snapshot reads before staging and both staging
stores before the conditional packet load. The selected load and a restore
may share a bundle because bundle loads observe memory before stores
commit. A later original observer reads the restored packet. An unproved
overlap, potentially trapping or externally observed instruction, or a
contract forbidding restoration makes the program ineligible.

## Relation to the seven-field producer

The reserve-plan SSA has 334 `vselect`, 256 `select_choice`, and 256
`demanded_packet_select` operations. It has zero scalar selects in both
the 12,027-op original and the 11,997-op `address-cse` variant. The
unchanged upstream plan is `docs/studies/stage1-graded-883-plan.json`.
This matcher therefore has zero sites on either reserve-plan graph.
The archive-specific seven-field recipe supplies its own seven-field row
producers and staged scatter readers. Porting those producers and readers
would give native SSA a typed deadline for the original Tree capture.
The snapshot pass exercises the same save/write/read/restore order on
packed rows that the native IR already exposes.

## Reproduction

Run the opt-in route and its original through greedy placement, the scratch
allocator, and lowered bundle replay. The reduced fixtures run both ABI
headers and predicates zero, one, and the maximum 32-bit unsigned word.
They compare the complete memory image against straight-line interpretation
of the original SSA, including two original reads of the borrowed Tree
windows after the select row.

```sh
./scripts/test.sh rust-shallow kernel_builder::transform::snapshot_table::tests -- --nocapture
./scripts/test.sh rust-shallow solves_both_routes_and_retains_faster_schedule -- --ignored --nocapture
```

The solver control uses a single worker, seed zero, and a separate
0.25 deterministic-unit budget for each arm. It chooses the shorter
replayed program from the original and forced arms. Each arm uses an
ordinary concrete SSA effect graph throughout scheduling.
