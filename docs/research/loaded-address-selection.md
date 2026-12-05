# Conditional address operands in the scheduler

The loaded-address field proof in #649 establishes that the two operands name the same memory word under every admitted packet selection. Its independent four-record fixture has fixed-program optima of 21 cycles for arithmetic and 22 for reuse. Both arms use the same 1,535-word scratch budget, all eight target loads, the existing packet reads and the same stores. The reused form removes two vector FMAs and introduces a dependency from each target load to a packet read. A joint scheduler should be able to retain arithmetic in this case.

## Current representation

[`AltGroup`](../../scheduler_rs/src/cpsat_scheduler/alt_groups.rs) requires each implementation to **define** every output with one of its own instructions. A field of an already-live packet is a scalar alias of an existing vector definition. It has no instruction in the alternate implementation, and its owner may already have mandatory readers. A template that moves or recomputes the field schedules extra work and changes the comparison.

Both the packet reads and target loads should remain single operations with stable IDs. Cloning the target loads into the group would also require transferring their memory edges, debug identity and results to whichever clone is selected. Keeping the operations and putting the packet dependency in `dep_ids` would instead delay the arithmetic implementation because both ends of that dependency are mandatory. The current output-read table guards scratch use by the presence of the producer and reader. It lacks a guard for a live reader choosing which live value to read.

## Minimal extension

Add a conditional operand binding to the alternative-group representation. Each binding names an existing operation and operand position, the original typed SSA value and the alternate typed SSA value. The first version can accept only operand zero of an existing scalar-addressed LOAD or VLOAD. The compiler supplies all eight bindings from the proof with one implementation choice for the pack. The loaded implementation can add zero operations because it binds existing values. The original uses the inline arithmetic.

- At expansion, resolve each bound scalar through its vector owner and retain the actual scalar for physical lowering. Validate definition order, unique binding ownership, operand type and unchanged operation identity. Require the producer of every bound source whenever its implementation and consumer are active. Keep effects and other directly observable operations mandatory. Only proven removable arithmetic may disappear.
- In the schedule, enforce the address RAW edge under the corresponding implementation literal. Keep the original memory edges in both forms. Statically tighten against unconditional edges or a relaxation across forms. If some other operand or scheduling constraint also needs a producer, that dependency keeps its own guard.
- In scratch accounting, add each read to the actual owner's last-use constraints under the same literal. A packet's non-address users may keep it live in both forms, while the selected address users may extend its lifetime. Exclusive arithmetic and its pure upstream setup should be present only when needed. Shared setup should be charged once. Reuse the same guards for scratch validation, hints and resource lower bounds.
- In resolution, patch the selected operand of the existing load, retain its ID, memory annotation and cycle, remove only absent pure producers and restore only the selected RAW edge. Use the ordinary allocator and physical lowering on the resolved operands.

This uses the existing choice literals and optional scheduling intervals. The missing piece is a choice on a **use of an existing value** that changes dependency and scratch lifetime without replacing the operation performing that use.

## Verification

First test one isolated binding with mandatory producer and consumer on each path. Fix each implementation in turn and check timing, live ranges and resolved operands, including an independent read of the original packet field. Add negative checks for an overlapping store, a wrong field, an ambiguous lane or a trapping operation in a removable cone.

On the four-record fixture, fix each implementation and require the published optima of 21 and 22 and matching physical cycle counts. Then open the binding and require a proof of 21 with the arithmetic implementation selected. Keep scratch and deterministic solve budgets matched, check all eight original load IDs and compare the entire final memory image under both supported header widths. A separate pressure fixture can increase independent VALU demand while preserving all packet consumers. Measure whether the saved FMAs outweigh the extra dependency instead of assuming a win.
