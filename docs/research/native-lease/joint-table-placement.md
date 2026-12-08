# Joint restored-table placement in native SSA

The native SSA caller can offer a single choice between two placements of a complete table. The checked region consists of four consecutive phases in the same field order: snapshot each tree word, store each payload, load each result, and restore each saved word. The two placements use disjoint sets of proved Tree-relative scalar addresses. Every word moves with the same alternative-group selector.

The [placement offer](../../../scheduler_rs/src/kernel_builder/transform/joint_table.rs) reuses an existing exact scalar address definition before the region when available, including one already consumed by a surrounding raw load. Otherwise the template pays for a new FLOW address definition. Both arms retain every snapshot, payload store, result load, and restore. The offer checks complete memory effects before constructing a single native alternative group. It derives the memory orders separately on both source-order programs. Optional memory edges apply when their endpoints issue and are dropped when deriving common clock bounds.

The offer accepts fixed, proved footprints and ordinary dependencies from the source operands and alias order. Admission checks enforce an immutable reserved zero and a closed program without barriers, external issue dates, live-outs, or packet scratch aliases. Before deriving any address facts, the offer verifies scratch operand roles,
the native encoding order of each selectable literal, and the machine word
of every tagged supplier. It checks ALU recipes using the same first-tag
lookup as the scheduler and verifies later suppliers if dead-code
elimination changes that lookup. An incorrect ALU encoding for either signed
or unsigned offsets can collapse two nominally distinct table rows and is
rejected.

The offer takes a typed site and alternate offsets. The
[scalar discovery helper](joint-table-discovery.md) can supply candidates. Finding and certifying the bank's full 64-field region, including its packet readers and lease lifetime, belongs to the separate full-kernel integration.

## Reduced comparison

Each test starts before either placement snapshots the tree. The cold case includes an independent input XOR and output store. Both cold placements must produce two addresses for the table. In the warm case the relocated addresses already serve independent raw loads whose results remain live. Relocation removes the two original table-only address definitions without adding new ones.

All solves used one worker, seed zero, and a 0.25 deterministic-unit budget. Each reached optimality. Lowering and allocation then replayed complete memory on both header ABIs at three seeds per arm.

| Workload | Original | Forced original in group | Forced relocated | Open |
| --- | ---: | ---: | ---: | ---: |
| Cold with independent workload | 12 | 12 | 12 | 12, original |
| Warm with reusable raw-load addresses | 11 | 11 | 10 | 10, relocated |

The warm relocated placement issues 26 instructions, while the warm original issues 28. Its open solve consumes 0.006320 deterministic units, and its forced relocated solve consumes 0.000337. Cold open and forced relocated consume 0.002459 and 0.000557 deterministic units respectively and both issue 29 instructions. These are reduced native scheduling comparisons.

Warm cases with selectable offsets +8 and −8 reached 10 cycles in all four
arms and passed complete memory replay on both ABIs. A separate native
lowering replay forces the ALU encoding. It reproduces the collapsed table
for the incorrect recipe and the distinct rows for the valid recipe.

## Replay

Use the native Rust build slot for the validation tests and the solver slot for the ignored comparison.

```sh
./scripts/test.sh rust-shallow joint_table
./scripts/test.sh rust-shallow relaxed_memory_dependencies_do_not_impose_inactive_windows
./scripts/test.sh rust-shallow joint_table_original_forced_and_open -- --ignored --nocapture
```
