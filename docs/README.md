# Documentation index

Start with the first five pages. Each later section lists the canonical page first.

## Start here

- [PERFORMANCE.md](PERFORMANCE.md): the best kernel of each approach (880 overall), with contracts, validation, reproduction commands and what limits each one. Canonical for current numbers.
- [PROGRESS.md](PROGRESS.md): how the native number came down to 902 and 891, with the history of those PRs.
- [ARCHITECTURE.md](ARCHITECTURE.md): today's pipeline (Stage 1 plan search, emission and transforms, greedy and CP-SAT scheduling, address assignment), and the intended two-model CP-SAT design, with implemented parts marked apart from design-only parts.
- [REFERENCE_880_KERNEL.md](REFERENCE_880_KERNEL.md): what the public 880-cycle kernel does, round by round, and which parts we reproduce.
- [ISA_REFERENCE.md](ISA_REFERENCE.md): the machine.

Working rules for the repository (build, tests, CI, generator options, skills) are in the root [CLAUDE.md](../CLAUDE.md). Known bugs are in [BUGS.md](../BUGS.md).

## Stage 1: choosing what to emit

- [EMISSION_STRUCTURE_MODEL.md](EMISSION_STRUCTURE_MODEL.md): the count model, its closed loop, and the dated Stage 1 refinements down to 953.
- `studies/`, newest first:
  - [stage1-portable-address-carry.md](studies/stage1-portable-address-carry.md) (902)
  - [reference-oracle-projection.md](studies/reference-oracle-projection.md) (919, 918)
  - [934-to-880-attribution.md](studies/934-to-880-attribution.md)
  - [shallow-overlap-consumer.md](studies/shallow-overlap-consumer.md)
  - [full-packet-bank-comparison.md](studies/full-packet-bank-comparison.md)
  - [stage1-bank-pointer.md](studies/stage1-bank-pointer.md) (934)
  - [deep-pointer-chains.md](studies/deep-pointer-chains.md)
  - [packet-grandchild-bank.md](studies/packet-grandchild-bank.md)
  - [composed-packet-plans.md](studies/composed-packet-plans.md) (935)
  - [packet-consumer-xor.md](studies/packet-consumer-xor.md)
  - [shared-route-addresses.md](studies/shared-route-addresses.md)
  - [950-to-880-attribution.md](studies/950-to-880-attribution.md)
- [EMISSION_ABLATION.md](EMISSION_ABLATION.md), [CRITICAL_PATH.md](CRITICAL_PATH.md), [TEMPORARY_MEMORY_TRANSFORMS.md](TEMPORARY_MEMORY_TRANSFORMS.md), [EXTRA_STORE_OPPORTUNITIES.md](EXTRA_STORE_OPPORTUNITIES.md).

## Emission and transforms

- [TRANSFORM_PIPELINE_AS_BUILT.md](TRANSFORM_PIPELINE_AS_BUILT.md) (what exists), [TRANSFORM_PIPELINE_DESIGN.md](TRANSFORM_PIPELINE_DESIGN.md) and [TRANSFORM_RULE_CATALOGUE.md](TRANSFORM_RULE_CATALOGUE.md) (the design; its rule numbers are cited by code).
- [CONST_SELECT_CHOICE_FLOW.md](CONST_SELECT_CHOICE_FLOW.md), [vload_optimization.md](vload_optimization.md).

## Gap and bounds

- [BOUND_GAP_ANALYSIS.md](BOUND_GAP_ANALYSIS.md), [PUBLIC_KERNEL_RESCHEDULE.md](PUBLIC_KERNEL_RESCHEDULE.md), [BASELINE_TO_BEST_GAP.md](BASELINE_TO_BEST_GAP.md), [PROBLEM_CONSTRAINTS.md](PROBLEM_CONSTRAINTS.md).

## Scheduling

- Greedy: [GREEDY_SHAPE_ABLATION.md](GREEDY_SHAPE_ABLATION.md) (current), [GREEDY_CONST_CHOICE.md](GREEDY_CONST_CHOICE.md), [STARTUP_AND_STALL_LOOP.md](STARTUP_AND_STALL_LOOP.md), [STALL_DEADLOCK.md](STALL_DEADLOCK.md), [SCRATCH_CEILING_DIAGNOSIS.md](SCRATCH_CEILING_DIAGNOSIS.md), [GREEDY_SCHEDULER_DESIGN.md](GREEDY_SCHEDULER_DESIGN.md) (February design notes).
- CP-SAT: [CPSAT_CONFIG_ABLATION.md](CPSAT_CONFIG_ABLATION.md), [CPSAT_LANE_MODEL.md](CPSAT_LANE_MODEL.md), [CPSAT_FEATURE_SURVEY.md](CPSAT_FEATURE_SURVEY.md), [CPSAT_VARIABLE_MODELLING_REVIEW.md](CPSAT_VARIABLE_MODELLING_REVIEW.md), [ENERGETIC_REASONING_FOR_UNIT_TASKS.md](ENERGETIC_REASONING_FOR_UNIT_TASKS.md), [ASAP_ALAP_SLOT_TIGHTENING.md](ASAP_ALAP_SLOT_TIGHTENING.md), [research/README.md](research/README.md).
- Windows: [WINDOW_OPTIMALITY_PROBE.md](WINDOW_OPTIMALITY_PROBE.md), [STARTUP_WINDOW_PROBE.md](STARTUP_WINDOW_PROBE.md), [SECTION_CHECK_AND_ROLLING_PROBE.md](SECTION_CHECK_AND_ROLLING_PROBE.md).
- Scratch: [LIVENESS_SPECIFICATION.md](LIVENESS_SPECIFICATION.md), [ALLOCATION_CONJECTURES.md](ALLOCATION_CONJECTURES.md), [RELAXED_SCRATCH_REFERENCE.md](RELAXED_SCRATCH_REFERENCE.md).

## History

- [round-progress.md](round-progress.md) (dated rows, "schedule / simulator") and [4-round-phase-results.md](4-round-phase-results.md) (February 4-round phases).
- [PICKUP_ASSESSMENT_2026-11.md](PICKUP_ASSESSMENT_2026-11.md), [OPTIMIZATION_PLAN.md](OPTIMIZATION_PLAN.md).
- The other January–February plans, ablations and bug investigations are listed, with a proposal for each, in [DOCS_CLEANUP_PROPOSAL.md](DOCS_CLEANUP_PROPOSAL.md).
