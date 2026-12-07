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

## Discovering full 16-round placements

An emit-only export of the height-10, 256-lane, 16-round fixture includes
`restored_packet_placement_windows`. The compiler derives it from the
checked ordinary SSA. Every Header access constrains the destination using
absolute word addresses under both seven- and eight-word header layouts.
The compiler identifies each original snapshot through its restore payload
and address. Foreign writes after the earliest snapshot and before the
first stage conservatively exclude intersecting destinations. From the
first stage through the last restore, foreign reads also constrain the window.
An observer of `[a, b)` excludes integer starts in
`[a - staged_words + 1, b)`. Subtracting the union of these forbidden
intervals leaves the possible starts. The compiler also excludes the
original read window and bounds the entire relocated VLOAD window.
Each representative goes through the normal admission and allocation
checks in its own compilation.

Mirrored scalar tree gathers use their existing proved level interval once
a restored table is requested. A whole-tree label for the R9 and R10
gathers had previously caused the observer check to refuse even the
original table. The actual R9 and R10 levels remain unavailable to the
borrow. With D3 setup first, the later D5 and D7 setup VLOADs occupy the
remaining space. Emitting D5 and D7 setup ahead of D3 leaves 452
possible starts, Tree+[36,488). The 24 staged words can end immediately
before Tree+511, and the full read window extends five words past the
staged payload. The fixture retains the same D5/D7 lookup and carry forms
under either setup order.

The comparison uses the two endpoints and the interior start that reuses the
most already emitted block-offset literals, with proximity to the interval
midpoint breaking a tie. This gives Tree+36, Tree+264 and Tree+487. The
endpoints bracket the eligible bank. The middle representative reuses all
three block-offset literals. This is a screening rule over the emitted
source, and the experiment schedules each representative independently.

On the historical compiler at `d548d1d81`, the five runs gave these results.

| Native arm | Greedy cycles | CP-SAT incumbent / bound | Deterministic units consumed |
| --- | ---: | ---: | ---: |
| D3 setup first, Tree+7 | 1,097 | 1,099 / 1,020 | 1.056075 |
| D3 setup last, Tree+7 | 1,099 | 1,102 / 1,020 | 1.047937 |
| D3 setup last, Tree+36 | 1,099 | 1,102 / 1,020 | 1.048023 |
| D3 setup last, Tree+264 | 1,099 | 1,102 / 1,020 | 1.047993 |
| D3 setup last, Tree+487 | 1,099 | 1,102 / 1,020 | 1.048074 |

Each arm above passed physical dataflow and both-layout replay. The
temporal verifier proved equality of all 304 output and protected words
on each layout for all three relocated starts against the original arm.
All six proofs completed by structural normalization before any SMT query.
The compiler rejects Tree+35 because of overlap with the original window
and Tree+488 because its last staged block touches the R9 raw gathers.

On that historical compiler all five CP-SAT models retained their native hints and stopped at the
deterministic limit. The open caller ran the five independent models,
consumed 5.248102 deterministic units, and selected the original setup
order and destination. The 1,020 bounds apply to these configured models.

On the reconciled compiler with main at `4636136ef`, the original and relocated
greedy controls reproduced 1,097 / 1,099 / 1,099 / 1,099 / 1,099 cycles.
The unchanged one-unit per-arm CP-SAT budget yielded five UNKNOWN outcomes.
Each solver recognized its complete feasible input hint before presolve.
No arm returned a solver incumbent or an emission-scoped bound. The five
arms consumed 1.088129, 1.088133, 1.082422, 1.082059, and 1.082766
deterministic units respectively (5.423510 in total). The comparison
reports no CP-selected layout. The separate greedy comparison selects
early Tree+7. The temporal check on the greedy controls compares 304
output and protected words per ABI against late Tree+7 for each of
the three relocated starts.

Run
`PYTHONPATH=. python docs/research/native-lease/compare_vector_tables.py <new-output-dir> --full`
in the solver slot to schedule the same five arms at 1 nominal deterministic
unit each. The open comparison spends 5 nominal units. Pass `--greedy`
to reproduce the stock schedules without running CP-SAT.
