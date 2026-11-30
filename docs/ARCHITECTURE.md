# Architecture: today's pipeline and the two-model design

Status as of 2026-11-30. The first half describes code that exists. The second half describes the intended design for scale, and marks which parts of it are implemented, partly implemented, or design only.

## 1. The pipeline today

A kernel is built in four steps. Each step has its own code.

| Step | What it decides | Code |
|---|---|---|
| **Stage 1: plan search** | Which representation each group uses in each round (tree access, packets, banks, pointers, address forms) and which rewrites run. Coverage is chosen as counts or quotas per transform family. | `scripts/emission_structure.py` (`calibrate`, `solve`, `measure`, `refine`, `loop`), `scripts/emission_refine.py`, `scripts/emission_loop.py`, and the choice modules `scripts/emission_memory_choices.py`, `scripts/emission_bank_pointer_choices.py`, `scripts/emission_packet_address_choices.py`, `scripts/emission_packet_choice.py`, `scripts/compose_packet_choices.py`, `scripts/emission_shared_route.py`. Plan format: `solver/emission_plan.py`. |
| **Emission and transforms** | The SSA program for the plan | `scheduler_rs/src/kernel_builder/emit_ssa.rs`, `ssa_emit.rs`; rewrites in `scheduler_rs/src/kernel_builder/transform/`, run by `pipeline/passes/transform.rs`. Rule catalogue: [TRANSFORM_PIPELINE_AS_BUILT.md](TRANSFORM_PIPELINE_AS_BUILT.md). |
| **Stage 2: scheduling** | The cycle, engine and lane binding of every op | Greedy: `scheduler_rs/src/kernel_builder/ssa_greedy/` (the shaped wavefront priority is in `wavefront.rs`). CP-SAT: `scheduler_rs/src/cpsat_scheduler/` (`model.rs`; window solves in `window.rs`). Per-section CP-SAT repair and the whole-program solve are driven from `kernel_builder/tick_tock_ssa/`. |
| **Address assignment and lowering** | The physical scratch address of every value | `scheduler_rs/src/address_assign.rs`, after scheduling. |

Every kernel is then checked by machine-to-SSA replay (`verification/kernel_dataflow.py`), numeric validation, and `scripts/check_upstream.sh --strict`. Plan studies also prove SSA equivalence against a control (`verification/ssa_equivalence.py`).

### How Stage 1 works

`refine` uses a CP-SAT count model. The model is calibrated from SSA built by the real emitter. It pools the ALU and VALU arithmetic and charges load, store and flow separately ([EMISSION_STRUCTURE_MODEL.md](EMISSION_STRUCTURE_MODEL.md#cp-sat-refinement-with-measured-issue-demand-november-29-2026)). CP-SAT proposes a plan. Each proposal is compiled, scheduled by the shaped greedy and run on the simulator. The incumbent is the plan with the fewest simulator cycles. No-good cuts exclude plans already proposed. The family choice modules add quotas for packet banks, carried pointers, two-bit paths and address carries, calibrated from matched trials ([stage1-bank-pointer.md](studies/stage1-bank-pointer.md), [stage1-portable-address-carry.md](studies/stage1-portable-address-carry.md)).

Every result on [PROGRESS.md](PROGRESS.md) comes from this loop. In practice the shaped greedy is what judges each Stage 1 proposal.

### What CP-SAT does in Stage 2 today

- **Whole-program solve.** It schedules every op and chooses the encodings (VALU-to-ALU shift lanes, SelectChoice, ConstChoice). It bounds scratch by word count or by pools (`--scratch-model`). It does not place addresses: `address_assign.rs` does that afterwards. At 16 rounds no whole-program solve has improved on its greedy start (CLAUDE.md, "Performance Status").
- **Per-section repair.** It reschedules only the sections where the greedy exceeds the scratch budget.
- **Window probe.** It re-solves a bounded window with everything outside pinned (`CPSAT_WINDOW_PROBE`, `scripts/window_optimality_probe.py`). The rolling pass applies windows one after another. Gains found on the reduced model are not confirmed by the full model ([WINDOW_OPTIMALITY_PROBE.md](WINDOW_OPTIMALITY_PROBE.md), [STARTUP_WINDOW_PROBE.md](STARTUP_WINDOW_PROBE.md)).

### Known limits of today's split

- Stage 1 decides one family at a time. The refinement doc says these sequential decisions leave joint search over access counts, placement and rewrites open ([EMISSION_STRUCTURE_MODEL.md](EMISSION_STRUCTURE_MODEL.md#cp-sat-refinement-with-measured-issue-demand-november-29-2026)).
- Stage 1's estimates are capacity counts. They miss precedence, local saturation and scratch lifetime. Plans with the same estimate can differ by many cycles ([950-to-880-attribution.md](studies/950-to-880-attribution.md#can-stage-1-identify-a-useful-neighborhood-cheaply), [composed-packet-plans.md](studies/composed-packet-plans.md)).
- No scheduler models offset-aware, overlapping scratch placement. The shallow-overlap consumer needs eight-word write intervals that overlap, a positive separation between overlapping loads, and a root read before its overwrite. Today's value-per-interval allocation cannot express that ([shallow-overlap-consumer.md](studies/shallow-overlap-consumer.md#whole-kernel-boundary)).

## 2. The intended design: two CP-SAT models

The design for scale splits the problem into two CP-SAT models. A narrow interface sits between them.

### Macro model: what to compute

- It **jointly selects** compatible representations and the instructions that implement them, across rounds and groups. For example: a packet layout, the address form that reads it, and the consumer of its lanes.
- It **counts shared work once.** That includes a table, an offset vector, a broadcast or a bank shared by several sites.
- It fixes the **interfaces** the micro model must honour: which values exist, their widths, their memory footprints and leases, and the ordering edges between them.

### Micro model: when and where

- It solves **exact bounded scheduling**: issue cycles, engine binding (including scalarised vector ops), and **scratch placement** (physical addresses, including overlapping windows). It does this inside a window, under the interfaces the macro model fixed.
- A window is dependency-closed. Issue positions and physical allocations at its boundary are pinned.

### Rules between the two models

1. **The greedy is an incumbent and a hint only.** It supplies a starting schedule, warm-start values and an upper bound. There is no must-win gate against it. A candidate is not rejected because its greedy schedule loses, and a micro solution does not have to beat the greedy to count.
2. **Feedback from micro to macro carries only proved conflicts.** An INFEASIBLE window becomes a cut, scoped to the interface choices that window fixed.
3. **A timeout is UNKNOWN, never infeasible.** It produces no cut and no feasibility conclusion.
4. **Results are accepted on exact replay.** A kernel counts only after the full-machine simulator, `check_upstream.sh --strict`, and machine-to-SSA replay on both header layouts.

### What exists and what is design only

| Piece of the design | Status | Where |
|---|---|---|
| Count model over representations, calibrated from the emitter, with simulator-measured acceptance | **Implemented** (Stage 1) | `scripts/emission_structure.py refine`, `scripts/emission_refine.py` |
| Shared setup charged once in the count model | **Partial.** Some families charge once-per-plan setup, such as the affine address offsets ([composed-packet-plans.md](studies/composed-packet-plans.md#search-and-checks)). There is no general mechanism. | family choice modules |
| Joint selection of representations and instructions across families | **Design only.** Today families are chosen in sequence, with quotas. | |
| Sound no-goods from measured builds (the floor bounds every schedule) | **Implemented** | `scripts/emission_loop.py` (`nogood` mode) |
| Exact whole-program scheduling and binding with a scratch-count constraint | **Implemented**, but it does not scale to 16 rounds | `scheduler_rs/src/cpsat_scheduler/model.rs` |
| Bounded window solve with a pinned boundary | **Implemented** for scheduling and binding | `scheduler_rs/src/cpsat_scheduler/window.rs`, `scripts/window_optimality_probe.py` |
| Scratch placement inside the micro model (physical addresses, overlapping windows) | **Design only.** Placement is a post-pass. | `scheduler_rs/src/address_assign.rs` (today's post-pass) |
| Micro-to-macro feedback of proved conflicts, with timeout treated as UNKNOWN | **Design only** | |
| Sequential refinement: alternating macro solves and bounded micro windows, each macro solve seeing earlier proved conflicts | **Design only.** The window probe's rolling pass refines schedules only. It sends nothing back to plan choice. | |
| Greedy as incumbent and hint, no must-win gate | **Partial.** CP-SAT takes the greedy as warm start and horizon. Stage 1 still ranks proposals by greedy-scheduled simulator cycles. | |

> **TODO (coordinator):** the "Astra" plan for matched compiler trials from the verified 902 and 880 captures is local commit `15b3f09` (`docs/studies/902-frontier/README.md`). It is not on any remote branch as of 2026-11-30, and a design addendum is still to come. Link both here once they are reachable from this page's base. Until then this page cites neither.

## Further reading

- [PROGRESS.md](PROGRESS.md): current numbers, the PR stack, reproduction.
- [REFERENCE_880_KERNEL.md](REFERENCE_880_KERNEL.md): what the public 880 kernel does, and what we reproduce.
- [EMISSION_STRUCTURE_MODEL.md](EMISSION_STRUCTURE_MODEL.md): the Stage 1 model and its loop.
- [TRANSFORM_PIPELINE_DESIGN.md](TRANSFORM_PIPELINE_DESIGN.md) and [TRANSFORM_PIPELINE_AS_BUILT.md](TRANSFORM_PIPELINE_AS_BUILT.md): how emission became a rewriting compiler.
- [GREEDY_SHAPE_ABLATION.md](GREEDY_SHAPE_ABLATION.md): the shaped greedy that judges Stage 1 proposals.
- [CPSAT_CONFIG_ABLATION.md](CPSAT_CONFIG_ABLATION.md) and [research/README.md](research/README.md): why whole-program CP-SAT stalls.
