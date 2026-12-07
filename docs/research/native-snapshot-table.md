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

The pass checks the active memory contract and proves the bounds of every
memory access on both layouts. It verifies the footprint of each possible
observer of the Tree windows against its actual address, including
observers that run before staging. The base can come from a scalar
header load or the Tree pointer lane of an entry header vector load.
On the seven-word layout that vector load also reads Tree word zero.
Both staging addresses depend on its pointer lane, so that original
read precedes staging through mandatory scratch dependencies.
Each generated access advertises
its exact block or the pair of possible selected blocks. The ordinary
dependency pass orders the snapshot reads before staging and both staging
stores before the conditional packet load. The selected load and a restore
may share a bundle because bundle loads observe memory before stores
commit. A later original observer reads the restored packet. An unproved
overlap, possible fault, independent scheduling constraint, or contract
that forbids even a temporary overwrite makes the program ineligible.
A fault could expose the Tree before the restore commits. The pass
also checks the scheduler's constant menu order and authenticates
every tagged supplier, including duplicates that could survive removal
of an earlier supplier.

## Relation to the seven-field producer

The reserve-plan SSA has 334 `vselect`, 256 `select_choice`, and 256
`demanded_packet_select` operations. It has zero scalar selects in both
the 12,027-op original and the 11,997-op `address-cse` variant. The
unchanged upstream plan is `docs/studies/stage1-graded-883-plan.json`.
This matcher therefore has zero sites on either reserve-plan graph.
A rebuilt extension reproduces the existing 883-cycle plan. Its D7 record
leases input Values, so the existing compiler validation refuses this
memory-changing transform on that plan before it reaches the matcher.
The archive-specific seven-field recipe supplies its own seven-field row
producers and staged scatter readers. Porting those producers and readers
would give native SSA a typed deadline for the original Tree capture.
The snapshot pass exercises the same save/write/read/restore order on
packed rows that the native IR already exposes.

## Reproduction

The rebuilt Python entry point also ran a two-round h3/b16 kernel with and
without `snapshot-table`. Both versions returned the same 44 bundles
and the same reported 42 cycles. The explicit opt-in reported zero sites.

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
2.0 deterministic-unit budget for each arm. It chooses the shorter
replayed program from the original and forced arms. Each arm uses an
ordinary concrete SSA effect graph throughout scheduling.

| Fixture | Greedy cycles original / snapshot | CP-SAT original cycles / bound | CP-SAT snapshot cycles / bound | Selected replay |
|---|---:|---:|---:|---|
| Packed selects | 25 / 18 | 25 / 25 | 18 / 18 | Snapshot |
| 24 disjoint stores per stream | 32 / 34 | 32 / 32 | 34 / 34 | Original |
| 40 disjoint stores per stream | 48 / 50 | 48 / 48 | 50 / 50 | Original |

Both STORE-pressure controls write one contiguous range of Indices and one
contiguous range of Values beyond the ordinary outputs. Every original STORE
has a distinct footprint, and both streams generate the addresses with
ordinary scalar SSA induction. All six schedules are optimal at the recorded
deterministic budgets. Independently, the forced source retains 62 and 94
STOREs. The first possible STORE is at cycle 2, so two STORE ports give
lower bounds of 33 and 49 cycles. The replayed originals finish below those
bounds. Taking the maximum over the individual SSA release times tightens
the STORE floors to 34 and 50. The test computes these floors from the
forced graph and checks the exact lowered STORE counts.

## Requirements for a joint CP-SAT choice

The selected replay in the table is a comparison of separately compiled
fixed routes. The snapshot transform currently exposes only those
routes. The existing scheduler gates RAW, WAR, and WAW constraints
with each optional endpoint’s presence literal, drops those edges from
unconditional bounds, and keeps only the selected effects in the resolved
program. A standalone scheduler test exercises both resolutions with an
unchanged mandatory memory edge and a guarded staging edge.

The normal alternative-group interface still requires each output VReg to
be the explicit destination of one alternative op. In the snapshot arm each
of the eight externally visible scalar outputs is an implicit lane of the
same vector load. The native open route needs an output binding that names
the defining vector and lane for each scalar result. Build expansion against
externally visible scalar outputs, attach each reader to the owning VLOAD
for issue precedence, and count overlapping lane readers against the same
vector live range. After resolving the arm, install the selected lane names
and owner together in `vector_group_lanes` and rebuild the reaching
definitions before allocation.

The group also needs a source-order memory projection for each arm.
Validate the projected borrow and its restore against the active frame,
derive edges to common observers in their actual positions, and keep each
edge conditional on the relevant effects. Remove unavailable edges before
reusing the original bound graph. Independently selectable groups that
touch the same storage need a projection for the overlapping lifetimes or
an explicit exclusivity relation. With that interface the open experiment
can offer the same two typed graphs as the fixed-arm controls without
charging scalar copies to materialize the selected lanes.
