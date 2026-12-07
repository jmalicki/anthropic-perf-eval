# Research notes: why CP-SAT stalls on this scheduling problem (November 2026)

Working notes of the investigation summarised in
[../ENERGETIC_REASONING_FOR_UNIT_TASKS.md](../ENERGETIC_REASONING_FOR_UNIT_TASKS.md). They are
kept as written, because each claim carries a tag saying how it was established (read in the
source, read in a paper in full or in part, abstract only, recollection, or our own inference)
and those tags are the value of the notes. Read a claim's tag before relying on it.

| File | What it covers |
|---|---|
| [Vectorization prior work](vectorization-prior-work.md) | Scalar/vector resource balance, solver-selected packs, joint selection and scheduling, and hardware validation for indexed loads |
| [Head/tail work formulations](head-tail-work-formulations.md) | Matched deterministic cost of the native constant floor, dense static constraints and shared Boolean counts on the 884 graph |
| [cpsat_9_15_internals.md](cpsat_9_15_internals.md) | How OR-Tools CP-SAT 9.15 handles a cumulative over thousands of unit intervals: presolve, propagators, the linear relaxation, cut generators, the bound workers, LNS under interleaved search, what changed in 10.0-rc.1, and eight ranked changes with a test for each |
| [optimal_instruction_scheduling_literature.md](optimal_instruction_scheduling_literature.md) | Exact instruction scheduling in compilers (Malik, McInnes, van Beek; Wilken, Heffernan; Unison; Shobaki): implied constraints, dominance rules, lower bounds, identical sub-graphs, register pressure, and the proof obligations each technique carries for our model |
| [recent_or_survey.md](recent_or_survey.md) | Operations-research and constraint-programming work since about 2015 on this problem class: search in other solvers, propagation for unit-duration cumulatives, time-indexed and decomposition bounds, structure exploitation, hardware scheduling; ranked shortlist |
| [recent_or_parts/](recent_or_parts/) | The four per-topic files behind the survey, with per-paper detail |
| [energetic_tightening_root_cause.md](energetic_tightening_root_cause.md) | Why the previous `--asap-alap-tightening energetic` rule excluded feasible schedules: the rule, the 6 rounds / batch 64 case, the minimal counterexample, and why the existing proofs did not cover it |
| [general_decomposition_method.md](general_decomposition_method.md) | The count-relaxation / certified-exclusion / exact-residual method stated domain-independently, with theorem status, preservation guarantees, prior art and a cross-domain evaluation plan |
| [adaptive-retiming/REGION_API.md](adaptive-retiming/REGION_API.md) | Witnessed scheduling regions, minimum collateral changes, and independent transfer checks on circuit and benchmark inputs |
| [public-reference-calendars.md](public-reference-calendars.md) | Verified public 861, 864, 865 and 880 instruction streams, scheduling and allocation mechanisms, and reproducible executed censuses |
| [public-kernels/README.md](public-kernels/README.md) | Pinned public program provenance, license notices and local verification/replay |
| [cfg-dataflow.md](cfg-dataflow.md) | All-path symbolic replay of kernels with jumps (`verification/cfg_dataflow.py`): indirect-target domains, case-table coverage, merging at rejoins, exact per-path cycles; the switch provider and the public 861 (861 cycles on every path) |
| [dispatch-rungs.md](dispatch-rungs.md) | Depth-3 record routing as the 861's dispatch, our dispatch prototype, our 895 gather and two select forms: one interface and one specification, every program proved on every path, cycles unloaded and under LOAD- or FLOW-bound background; what the 861 gains (LOAD) and why the native splice lost |
| [cfg-emitter-interface.md](cfg-emitter-interface.md) | What `--validate` needs from scheduler_rs for a branching kernel: declared case tables, region markers, key-word domains, both header layouts, the per-path cycle report |
| [native-dispatch-w10.md](native-dispatch-w10.md) | Native dispatch built the 861's way (`native-chain`): proved, matches the 861 encoding in every rung regime; sizing on the 892 (dispatch does not pay while arithmetic and FLOW bind) and the compiler path |
| [Native resource-order search](native-resource-order-search.md) | Four native starts on one full model, time to first incumbent, and the limits of critical-path repair under exact engine capacities |
| [Native issue-capacity windows](../studies/native-issue-capacity-windows.md) | Checkable multi-cycle resource conflicts and exact CP-SAT decisions on native schedule neighborhoods |
| [tail-window-cpsat.md](tail-window-cpsat.md) | Deterministic-budget experiment on a pinned tail window of the collapsed greedy schedules, with the model restrictions and warm-start comparison |

Notes on reading them:

- They were written before the fix. Where the root-cause note says "the rule" or cites
  `bounds.rs:1187-1265`, it means `tighten_asap_alap_by_slots`, which has since been removed and
  replaced by `scheduler_rs/src/cpsat_scheduler/resource_bounds.rs`.
- Scripts named `rc/...` and files "in the session scratchpad" were throwaway and are not in the
  repository. The checks that matter were redone as `verification/resource_bounds.py` and the
  tests in `resource_bounds.rs` and `cpsat_scheduler/tests.rs`.
- Several papers could not be fetched (publisher sites refused automated download). Each note
  lists what was and was not read; statements about unread papers are marked as recollection.
- One result in the survey's section 3.2 (a counting time-indexed model) was attempted during
  the investigation with a wrong op-to-variable mapping; the bound it printed was withdrawn and
  appears nowhere in these notes.
