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

### Measured reduction in Stage 2 model size

A historical 16-round whole-kernel CP-SAT run built **109,240 variables and 584,831 constraints**. In a later experiment, Stage 2 modeled 32 address-selection sites and pinned the surrounding work to the 902 schedule. This bounded instance excludes the original 902 placement: one required setup op precedes the slice's start cycle and one carry reader follows its horizon (probe/dense32-witness cc6d2e4f). The counts measure model size, not a feasible re-schedule of the kernel. The resulting model had **2,870 variables and 10,607 constraints before presolve**. The bounded job used about **1/38 as many variables**. The two runs cover different scheduling decisions, so this measures the scale of the jobs we can give Stage 2. Attributing a share of that reduction to Stage 1 alone would require a comparison on the same scheduling problem. [Whole-kernel study](WINDOW_OPTIMALITY_PROBE.md) · [32-site solver record](studies/stage2-model-size/dense32.mono.json)

The same 32-site instance also shows what branch restrictions bought us. One branch required all sites to use a single address encoding. Both runs built 2,870 variables. CP-SAT presolve retained 2,128 with all encodings open and 1,018 in the restricted branch. Both runs timed out after 60 seconds. The next model-size milestone is to omit alternatives excluded by Stage 1 when constructing each branch and measure the variable count *before* presolve. [Unrestricted slice](studies/stage2-model-size/dense32.mono.json) · [Single-encoding branch](studies/stage2-model-size/dense32.allb.json)

Current sizes on the 895 incumbent (2026-12-01, `eadfe848`): the whole-program scheduling model has **79,744 variables, 343,045 constraints and 57,624 intervals** (13,347 SSA ops; 79,028 variables after presolve); Stage 1's models have 111 to 201 variables. [CPSAT_MODEL_SIZES.md](CPSAT_MODEL_SIZES.md)

### Known limits of today's split

- Stage 1 decides one family at a time. The refinement doc says these sequential decisions leave joint search over access counts, placement and rewrites open ([EMISSION_STRUCTURE_MODEL.md](EMISSION_STRUCTURE_MODEL.md#cp-sat-refinement-with-measured-issue-demand-november-29-2026)).
- Stage 1's estimates are capacity counts. They miss precedence, local saturation and scratch lifetime. Plans with the same estimate can differ by many cycles ([950-to-880-attribution.md](studies/950-to-880-attribution.md#can-stage-1-identify-a-useful-neighborhood-cheaply), [composed-packet-plans.md](studies/composed-packet-plans.md)).
- No scheduler models offset-aware, overlapping scratch placement. The shallow-overlap consumer needs eight-word write intervals that overlap, a positive separation between overlapping loads, and a root read before its overwrite. Today's value-per-interval allocation cannot express that ([shallow-overlap-consumer.md](studies/shallow-overlap-consumer.md#whole-kernel-boundary)).

## 2. The intended design: two CP-SAT models

The design for scale is one optimization split into two bounded CP-SAT models. Both optimize execution cycles and exchange interface constraints. The split exists to limit solve size.

Source: the Astra plan (local commit `2a38b49`, not yet pushed). This page summarises it in its own words and does not link it. Everything in this section is **design**, except the rows marked implemented in the table at the end.

The plan's main addition is that the two models form **one bounded optimization**, not a pipeline of stages:
- Both models optimize the same objective, execution cycles.
- They exchange interface constraints in both directions.
- The macro model leaves instruction realization open for the micro model to decide.
- Splitting into windows only limits solve size. It does not change the question being solved.

### Macro model: what to compute

- **A catalogue of region implementations.** Start from the portable traversal before any instruction form is chosen. Follow the DAG from a packet access to its branch bits, its root and child uses, and any downstream address consumer. Enumerate a few local implementation templates for that connected region. The current 902 implementation is always one of them.
- **Each template declares its interface:** typed inputs and outputs (with lane maps), private instructions, shared definitions, external live-outs, and memory and scratch effects. A packet-table producer also declares record order and full load footprint.
- **It jointly selects a cover.** Each implementation is a Boolean. Every demanded semantic value gets exactly one compatible provider. Selecting an implementation demands its inputs. Alternative covers of the same effect are mutually exclusive. A shared table's layout is coupled to all its readers.
- **It counts shared work once.** A shared definition is active when any consumer needs it, including unchanged external readers. It is then charged once, whether it is a bias vector, a broadcast, a retained intermediate, a routed address or a packet load. This stops two consumers both claiming credit for removing the same op, and stops a rewrite from silently deleting a value used elsewhere.
- **Its objective is a coarse makespan.** It is estimated from separate flow, load and store capacities, legal ALU/VALU encodings, dependency length and per-window demand, with any pause bundles a candidate keeps charged consistently. Our shipped kernels keep two standalone pauses; the public 880 has none. Only proved bounds become hard cuts. Unconfirmed scratch pressure and sampled timing are penalties.
- **Its output is a proposal:** the cover, its boundary values, representations and layouts, effect order, and coarse resource and timing allowances. A small, bounded number of distinct portfolios is proposed, using no-goods on the exact selection or on distinct resource profiles.

### Runtime jump selection

The plan includes **runtime jumps as an instruction-selection choice**. When several operations use the same bounded selector, the compiler can discover a region with a common entry and a common continuation. Stage 1 can offer straight-line selects, a conditional branch chain, a computed indirect jump into equal-stride case bodies, or an indirect jump through a table of code addresses. All alternatives must produce the same live outputs and observable memory effects for every reachable key.

The public 861 kernel shows why to consider this family. In one dispatch stage, two eight-way keys select one of 64 two-bundle bodies. The choice supplies two XOR source operands and four store source operands. The other issue engines continue working while the FLOW engine jumps. The machine has one shared program counter, so a candidate covering several lanes must describe exactly how it packs their keys or serializes their work. [Public instruction stream](https://github.com/rosadeImar/paradigm-puzzles/blob/7703d8d1c4c0645dea778203f453005e1c654f11/take-home/perf_takehome.py) · [Dispatch trace and reproduction](https://github.com/jmalicki/anthropic-perf-eval/pull/151)

The macro model prices key formation, FLOW issues, code footprint, any target-table initialization and loads, and the join. It keeps per-path resource and dependency bounds for the worst-case objective. Work shared by all cases is charged once per execution. Path correlations matter when several dispatches are chained. Exclusions need a proof for the relevant reachable paths.

An optional control-flow stage can lay out cases and relocate targets while leaving choices open for the scheduler. The micro model can schedule each reachable body against its entry and exit contract, including useful work coissued with the jump. The first acceptance tests should include a case where CP-SAT selects a jump, another where it selects straight-line code, and a non-tree workload. A kernel counts as an improvement after the ordinary entry point materializes the chosen plan and the strict grader executes it.

### Micro model: when and where

- It takes a **connected window** around the binding interfaces. The window includes the competing ops that may move, and the values live into and out of it.
- Inside the window it chooses **exactly**:
  - the instruction realization (scalar or vector, engine);
  - scratch addresses or aliases;
  - issue cycles.
- It enforces per-bundle capacities, precedences and latencies, scratch alignment, all eight words of every vector read and write, memory RAW/WAR/WAW edges, and live ranges crossing the boundary.
- It minimises the makespan, or the boundary completion times that constrain the whole kernel.
- Each window solve has a short, deterministic budget. No whole-kernel register solve is needed.

### Rules between the two models

1. **The greedy is an incumbent and a hint only.** It can seed placements and supply upper bounds. There is no must-win gate against it. Promising macro choices go to the micro model even when the greedy ties or regresses. A threshold prunes only with an admissible bound. A graph that cannot reach 880 can still improve on 902.
2. **Feedback carries only proved conflicts.** A proven semantic or physical incompatibility cuts only the implicated conjunction of choices and its boundary conditions. Infeasibility under pinned neighbours or an artificial quota is provisional. The macro model may then relax the window, the timing, the interface or the neighbouring choices, and re-solve.
3. **A timeout is UNKNOWN, never infeasible.** A slow but feasible portfolio updates cost estimates. It does not exclude its parts from other portfolios.
4. **Refinement is sequential.** When lowering reveals a new route or a shared live definition, it is exposed as a conditional implementation under its parent choices, and the macro model re-solves with those parent choices free.
5. **Acceptance is exact.** A micro solution is stitched into the program. It becomes the incumbent only after full-machine simulation and proofs on both header layouts. The winning macro choices and micro realization are serialized for replay.

### What exists and what is design only

| Piece of the design | Status | Where |
|---|---|---|
| Count model over representations, calibrated from the emitter, with simulator-measured acceptance | **Implemented** (Stage 1) | `scripts/emission_structure.py refine`, `scripts/emission_refine.py` |
| Region catalogue and joint cover selection with typed interfaces | **Design only.** Today families are chosen in sequence with quotas. The address selector enumerates transitions and bias modes on measured parent plans. | today: `scripts/emission_packet_address_choices.py` |
| Shared work charged once | **Partial.** Some families charge once-per-plan setup, such as the affine address offsets ([composed-packet-plans.md](studies/composed-packet-plans.md#search-and-checks)). There is no general mechanism. | family choice modules |
| Sound no-goods from measured builds (the floor bounds every schedule) | **Implemented** | `scripts/emission_loop.py` (`nogood` mode) |
| Exact whole-program scheduling and binding with a scratch-count constraint | **Implemented**, but it does not scale to 16 rounds | `scheduler_rs/src/cpsat_scheduler/model.rs` |
| Bounded window solve with a pinned boundary | **Implemented** for scheduling and binding | `scheduler_rs/src/cpsat_scheduler/window.rs`, `scripts/window_optimality_probe.py` |
| Scratch placement inside the micro model (addresses, overlapping vector windows) | **Design only.** Placement is a post-pass. | today: `scheduler_rs/src/address_assign.rs` |
| Micro-to-macro feedback of proved conflicts, timeout as UNKNOWN | **Design only** | |
| Sequential refinement with conditional sub-catalogues | **Design only.** The window probe's rolling pass refines schedules only, with no feedback to plan choice. | |
| Greedy as incumbent and hint, no must-win gate | **Partial.** CP-SAT takes the greedy as warm start and horizon. Stage 1 still ranks proposals by greedy-scheduled simulator cycles. | |

The first regions the plan targets are listed on [PROGRESS.md](PROGRESS.md#next-planned-trials-design-not-measured).

> **TODO (coordinator):** link the Astra plan (local commit `2a38b49`, `docs/studies/902-frontier/README.md`, not yet pushed) once it is on a branch this page's base can reach.

## Further reading

- [COMPILER_SUBSTRATES.md](COMPILER_SUBSTRATES.md): the pipeline as layers of reusable substrates, where benchmark facts leak into generic code, and the phase interface (alternatives, certificate, bound, hint).
- [PERFORMANCE.md](PERFORMANCE.md): current numbers per approach and reproduction.
- [PROGRESS.md](PROGRESS.md): history, the PR stack, reproduction of earlier milestones.
- [REFERENCE_880_KERNEL.md](REFERENCE_880_KERNEL.md): what the public 880 kernel does, and what we reproduce.
- [EMISSION_STRUCTURE_MODEL.md](EMISSION_STRUCTURE_MODEL.md): the Stage 1 model and its loop.
- [TRANSFORM_PIPELINE_DESIGN.md](TRANSFORM_PIPELINE_DESIGN.md) and [TRANSFORM_PIPELINE_AS_BUILT.md](TRANSFORM_PIPELINE_AS_BUILT.md): how emission became a rewriting compiler.
- [GREEDY_SHAPE_ABLATION.md](GREEDY_SHAPE_ABLATION.md): the shaped greedy that judges Stage 1 proposals.
- [CPSAT_CONFIG_ABLATION.md](CPSAT_CONFIG_ABLATION.md) and [research/README.md](research/README.md): why whole-program CP-SAT stalls.
