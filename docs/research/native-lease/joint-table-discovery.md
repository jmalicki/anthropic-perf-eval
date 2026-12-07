# Discovering joint table placements in emitted SSA

The source-order discovery pass inspects operations emitted by the ordinary
compiler. It looks for a contiguous scalar snapshot, payload store, result load
and exact restore sequence. For each such region, it proposes equal
displacements that reuse at least one earlier scalar Tree-load address. The
addresses come from operand definitions checked against the load's footprint
and benchmark geometry. Discovery and admission authenticate the same scalar
constant menus and tagged suppliers before using address facts. A malformed
encoding leaves the structural census intact and supplies no placement.
The caller can pass a proposal to `joint_table::offer`,
which still checks the complete program, verifies both footprints, and charges
every snapshot, store, load and restore in each arm.

| Compiler input | Emitted ops | Tree stores | Unmodified snapshot restores | Supported scalar spans |
| --- | ---: | ---: | ---: | ---: |
| Default height 10, 256 lanes, 16 rounds | 12,321 | 0 | 0 | 0 |
| Existing restored D3 plus D5/D7 packet configuration, height 9, 256 lanes, 9 rounds | 8,160 | 6 | 3 vector blocks | 0 |

The restored packet compiler input uses the configuration exercised by
`test_restored_tree_record_retains_frame_and_real_d7_packet` with unanchored D7
lookups. Its D3 borrow uses full vector snapshots and writes. Its readers
span rounds and use computed packet addresses, so the scalar discovery pass
has no admissible span. A native relocation there requires a proof for the
full read footprints, the vector scratch aliases, and all address consumers
that cross the lifetime of the table.

## Source-derived control

The reduced control retains the compiler's actual header reads of the Tree
and Values pointers and its D3 reads of Tree words 7 through 10. It follows
their complete scalar operand definitions before the source's first memory
write, including producers named by retained constant encodings. The experiment adds a two-word scalar staged table at Tree words
37 and 38, using the loaded words 9 and 10 as payload. It observes each
result by XORing it with the already loaded word 7 or 8 and storing it to an
output word. Discovery finds five equal-displacement proposals. Three reuse
both addresses. The measured arm uses the first, Tree words 7 and 8. Its
snapshot, stage, read and restore operations use the address producers of
the earlier D3 loads without creating new address operations.

All comparisons used one worker, seed 0 and a budget of 0.25 deterministic
units per arm. The columns show proven makespans. The open arm selected
the original placement on the source-derived control. All lowered arms
matched complete benchmark memory on both header ABIs with three fixtures
per ABI.

| Control | Original | Forced original | Forced relocated | Open |
| --- | ---: | ---: | ---: | ---: |
| D3 producer slice and scalar staging | 10 | 10 | 10 | 10 |
| Synthetic warm addresses | 11 | 11 | 10 | 10 |
| Synthetic cold addresses | 12 | 12 | 12 | 12 |
| Reusable addresses with signed literal +8 | 10 | 10 | 10 | 10 |
| Reusable addresses with signed literal −8 | 10 | 10 | 10 | 10 |

All 20 matched arms on the reconciled source proved the reported lengths.
The source-derived open arm consumed 0.002282258 deterministic units.
The signed and unsigned malformed encoding controls refuse to offer or
discover a placement. The original and relocated controls keep their
restored Tree frame on both ABIs.

Run the structural discovery tests with
`./scripts/test.sh rust-shallow joint_table -- --nocapture`. In the solver
slot, run the ignored matched test with
`./scripts/test.sh rust-shallow joint_table_original_forced_and_open -- --ignored --nocapture`.
The tests print the discovered destinations, solver status, deterministic
time, and selected arm.
