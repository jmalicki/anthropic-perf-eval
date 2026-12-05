# Conditional address operands in the scheduler

The loaded-address field proof in #649 establishes that the two operands name the same memory word under every admitted packet selection. Its independent four-record fixture has fixed-program optima of 21 cycles for arithmetic and 22 for reuse. Both arms use the same 1,535-word scratch budget, all eight target loads, the existing packet reads and the same stores. The reused form removes two vector FMAs and introduces a dependency from each target load to a packet read. A joint scheduler should be able to retain arithmetic in this case.

## Why the existing implementation groups were insufficient

[`AltGroup`](../../scheduler_rs/src/cpsat_scheduler/alt_groups.rs) requires each implementation to **define** every output with one of its own instructions. A field of an already-live packet is a scalar alias of an existing vector definition. It has no instruction in the alternate implementation, and its owner may already have mandatory readers. A template that moves or recomputes the field schedules extra work and changes the comparison.

Both the packet reads and target loads should remain single operations with stable IDs. Cloning the target loads into the group would also require transferring their memory edges, debug identity and results to whichever clone is selected. Keeping the operations and putting the packet dependency in `dep_ids` would instead delay the arithmetic implementation because both ends of that dependency are mandatory. The current output-read table guards scratch use by the presence of the producer and reader. It lacks a guard for a live reader choosing which live value to read.

## Conditional address bindings

Enable `--cpsat-loaded-address-field-choice` to offer a proven address binding in a whole-kernel solve. A binding specifies an existing scalar-addressed LOAD or VLOAD and the scalar field that can serve as operand zero. The existing operand remains the inline implementation. One choice over the pack governs all eight bindings in the fixture. The loaded implementation emits zero additional operations.

- At expansion, resolve each bound scalar through its vector owner and retain the actual scalar for physical lowering. Validate definition order, unique binding ownership, operand type and unchanged operation identity. Require the producer of every bound source whenever its implementation and consumer are active. Keep effects and other directly observable operations mandatory. Only proven removable arithmetic may disappear.
- In the schedule, enforce the address RAW edge under the corresponding implementation literal. Keep original memory edges in both forms and materialize alias edges that the inline dataflow previously implied. An alternate can remove the dataflow path that justified omitting an edge. Statically tighten against unconditional edges or a relaxation across forms. If some other operand or scheduling constraint also needs a producer, that dependency keeps its own guard.
- In scratch accounting, add each read to the actual owner's last-use constraints under the same literal. A packet's non-address users may keep it live in both forms, while the selected address users may extend its lifetime. Exclusive arithmetic and its pure upstream setup should be present only when needed. Shared setup should be charged once. Reuse the same guards for scratch validation, hints and resource lower bounds.
- In resolution, patch the selected operand of the existing load, retain its ID, memory annotation and cycle, remove only absent pure producers and restore only the selected RAW edge. Use the ordinary allocator and physical lowering on the resolved operands.

The binding uses the existing choice literals and optional scheduling intervals. Scratch intervals still belong to the real producers. The choice changes what a mandatory operation reads and how long the real source must stay live.

## Verification

The four-record fixture fixes each binding implementation inside the choice model and opens the choice in the normal scheduling pipeline. Each solve uses one worker, seed 0, fixed LOAD constants, disabled VALU shifts, a four-unit deterministic cap and 1,535 scratch words. The forced solves start without the inline greedy hint.

| Choice | Selected operands | Objective and bound | Lowered cycles | Deterministic time consumed |
| --- | --- | ---: | ---: | ---: |
| Fixed arithmetic | Arithmetic | 21 | 21 | 0.011144 |
| Fixed fields | Loaded fields | 22 | 22 | 0.219103 |
| Open | Arithmetic | 21 | 21 | 0.026169 |

The fixed controls check that the original operation IDs, destinations, memory annotations and memory edges survive selection. The selected packet dependency also survives export for schedule compaction. A separate forced control preserves a pause with explicit memory edges and rejects an offer if it could drop a non-data precedence reaching the pack through its original address computation, including a shared setup instruction that survives. The loaded arm removes the address pack and three exclusive setup operations. All three choices replay the entire final memory image under both supported header widths. The matcher retains its negative fixtures for wrong or overwritten fields, ambiguous lane writers, reserved zero writes and trapping operations.

## Calibration lookup with a longer address dependency

A second program evaluates a degree-16 calibration polynomial at a signed channel class for each of eight inputs. The class is `(input & 3) - 1`, giving four sample offsets of 127, 129, 169 and 328441 from the sample base. The output adds the packet payload, the stored absolute sample address and the sample word. Both implementations already read the packets and keep both fields for this calculation. The arithmetic implementation uses Horner's rule to compute the address independently. An oracle evaluates the polynomial as a sum of powers and checks the entire memory image, including packet initialization and outputs.

The production matcher offered one group containing all eight address operands. The fixed and open solves used the same 1,535-word scratch budget, four-unit deterministic cap, one worker, seed 0, fixed LOAD constants and disabled VALU shifts.

| Choice | Selected operands | Objective and bound | Lowered cycles | Vector FMAs | Deterministic time consumed |
| --- | --- | ---: | ---: | ---: | ---: |
| Fixed arithmetic | Arithmetic | 30 | 30 | 19 | 0.059117 |
| Fixed fields | Loaded fields | 23 | 23 | 2 | 0.124617 |
| Open | Loaded fields | 23 | 23 | 2 | 0.168173 |

All three schedules preserved the original memory operations and their ordering and passed full-memory replay on four inputs under each header width. The loaded arms also preserved each packet-to-target dependency in the exported schedule. A separate run through the public opt-in pipeline selected loaded fields and proved and replayed 23 cycles in 0.213124 deterministic units. The reused field removes 17 vector FMAs, including the dependent Horner evaluations and the final address pack. Here their latency costs more than waiting for the packet read, so the scheduler selects reuse. The two fixtures establish different profitable choices under the same machine and budget.
