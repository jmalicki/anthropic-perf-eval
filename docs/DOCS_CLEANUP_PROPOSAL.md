# Docs and artifact cleanup: proposal

Status: proposal, 2026-11-30. Nothing here has been moved or deleted. Historical evidence stays in the repository. "Archive" means moving files under `docs/history/` (or `archive/` for root artifacts) with an index and updated links, not deleting them. Age alone is never a reason to touch a file.

For each item: the source that supersedes it, the evidence that must stay reproducible, and a recommendation.

## Root-level tracked artifacts (January–February 2026)

26 files at the repository root are early scheduler outputs and notes. Inbound references were counted with `git grep` on the file name.

| Paths | Superseded by | Evidence to keep | Recommendation |
|---|---|---|---|
| `COMMIT_PLAN.md` | The PR workflow | None. No inbound references. | Archive |
| `investigation_summary.md`, `high_impact_ops_analysis.md`, `completion_cycle_vs_alap_explanation.md`, `cascading_optimization_results.md`, `cascading_optimization_analysis.py` | [GREEDY_SCHEDULER_DESIGN.md](GREEDY_SCHEDULER_DESIGN.md), [ASAP_ALAP_PRECEDENCE_OFFSETS.md](ASAP_ALAP_PRECEDENCE_OFFSETS.md) | The notes and the script that produced the results file. No other inbound references. | Archive together |
| `baseline_slot_util.{json,svg}`, `optimized_slot_util.{json,svg}`, `slot_utilization.{json,svg}`, `current.{json,svg}`, `baseline_schedule.json`, `prefix_sum_schedule.json`, `trace.json` | `scripts/schedule_report.py`, `scripts/slot_usage_by_decile.py` | The snapshots. Today's emitter cannot regenerate them. | Archive. `current.json` is tracked although `.gitignore` lists it. |
| `optimization_run.log`, `optimized_with_lp_params.json`, `schedule_analysis.json` | | `optimization_run.log` is cited by [CPSAT_VARIABLE_MODELLING_REVIEW.md](CPSAT_VARIABLE_MODELLING_REVIEW.md) and names `optimized_with_lp_params.json`; `schedule_analysis.json` has no inbound references. `schedule_analysis.json` is tracked although `.gitignore` lists it. | Archive next to that doc and update its links |
| `ablation_log_*.txt` (4), `ablation_results.json`, `ablation_results_3r_64b_1800s.json` | | Cited by `ABLATION_3R_64B_1800S.md`, `ABLATION_4ARM_2R_64B_600S.md` and the `use-ablation-analysis` skill. `scripts/run_asap_alap_ablation.py` and `scripts/analyze_ablation_results.py` default to `ablation_results.json`. | **Keep** until the script defaults move with them |

## Duplicated or superseded docs

| Paths | Superseded by | Evidence to keep | Recommendation |
|---|---|---|---|
| `docs/TRACE_ANALYSIS_ROOT_CAUSE.md` and `docs/debugging/TRACE_ANALYSIS_ROOT_CAUSE.md` | Each other: the files are byte-identical | One copy. `docs/debugging/4ROUND_KERNEL_DEEP_DEBUG_RESULTS.md` cites it by name. | Consolidate: keep the `docs/debugging/` copy and make the top-level file a one-line pointer |
| `docs/CPSAT_IMPROVEMENTS.md`, `docs/CPSAT_SOLVING_SPEED_IMPROVEMENTS.md` | [research/README.md](research/README.md), [CPSAT_CONFIG_ABLATION.md](CPSAT_CONFIG_ABLATION.md) | Both proposals. The second still cites the old single-file `cpsat_scheduler.rs`. | Consolidate into one history page with a status line per proposal |
| `docs/OPTIMIZATION_PLAN.md`, `docs/PICKUP_ASSESSMENT_2026-11.md` | [PROGRESS.md](PROGRESS.md) | Both pages. Their "Superseded" banners now point to PROGRESS.md. | Keep |
| `docs/round-progress.md`, `docs/4-round-phase-results.md` | [PROGRESS.md](PROGRESS.md) for current numbers | The history rows, with their "schedule / simulator" form | Keep as history. CLAUDE.md now labels the 4-round page as history. |
| `docs/studies/950-to-880-attribution.md` | [934-to-880-attribution.md](studies/934-to-880-attribution.md) (on the #129/#131 stack) for the gap numbers | The 950 plan replays byte-identically and is the CSE control for later studies | Keep |
| The intro of `docs/EMISSION_STRUCTURE_MODEL.md` (953 headline plus three "Superseded" paragraphs); sections from "CP-SAT refinement with measured issue demand" on | [PROGRESS.md](PROGRESS.md); the Stage 1 study pages in `docs/studies/` | All sections, commands and plan files in `docs/emission_plans/` | Consolidate. Replace the intro with a pointer to PROGRESS.md. Move the dated Stage 1 sections to `docs/studies/`, leaving anchors that redirect. |
| The CLAUDE.md option reference (about 150 lines under "Generating Kernels") | `generate_ssa_kernel.py --help`, the linked design docs | Every measured figure the option text quotes | Consolidate into a `docs/GENERATOR_OPTIONS.md` linked from CLAUDE.md. CLAUDE.md is loaded into every agent session, so its length has a cost. |

## Early plans and investigations (January–February 2026)

These record designs and bug hunts from before the November restart. Each needs a one-line status before it can be archived. This proposal does not assign those statuses.

| Paths | Canonical source now | Recommendation |
|---|---|---|
| `docs/partition_analysis.md`, `docs/lazy_partition_analysis.md`, `docs/LAZY_PARTITION_IMPL_PLAN.md` | None. No inbound links. | Archive with an index entry |
| `docs/CPSAT_SCHEDULER_IMPLEMENTATION.md`, `docs/CRITICAL_TESTS_PLAN.md`, `docs/LIVENESS_CONSISTENCY_PLAN.md`, `docs/UNIFY_SCRATCH_LIVENESS_PLAN.md`, `docs/ELEMENT_WISE_VALU_SHIFT_DEPENDENCIES.md`, `docs/VALU_SHIFT_VBROADCAST_DEPENDENCY_OPTIMIZATION.md`, `docs/CP_SAT_VBROADCAST_ELIMINATION_PLAN.md`, `docs/HYPOTHESIS_QUANTIFICATION_PLAN.md`, `docs/CP_SAT_CUSTOM_SUBSOLVER.md` | The code, [LIVENESS_SPECIFICATION.md](LIVENESS_SPECIFICATION.md), [ARCHITECTURE.md](ARCHITECTURE.md) | Add a status line to each (implemented, partly implemented, or not pursued), checked against the code, then archive |
| `docs/ABLATION_ANALYSIS.md`, `docs/ABLATION_STUDY_RESULTS.md`, `docs/ABLATION_3R_64B_1800S.md`, `docs/ABLATION_4ARM_2R_64B_600S.md`, `docs/ABLATION_SYMMETRY_VS_ENERGETIC_*.md` | [CPSAT_CONFIG_ABLATION.md](CPSAT_CONFIG_ABLATION.md), [ENERGETIC_REASONING_FOR_UNIT_TASKS.md](ENERGETIC_REASONING_FOR_UNIT_TASKS.md) | Keep, with a banner saying they were measured before #84 replaced the unsound energetic rule. Archive together later. |
| `docs/debugging/*`, `docs/2r_16b_zero_gap_validation_findings.md`, `docs/4r8b-depth3-root-cause-steps.md`, `docs/5r_256_depth3_trace_findings.md`, `docs/CP-SAT-minimal-failing-case.md`, `docs/MINIMAL_REPRO_VALIDATION.md`, `docs/INDUCE_FMA_FAILURE.md` | `BUGS.md` | Keep. Move the top-level ones into `docs/debugging/` and link each from its BUGS.md entry. |

## Keep as is (reproduction evidence)

- `docs/studies/*.json`: plans and trial traces. Exact replays and the matched controls depend on them. Example: the 902 proof uses the 906 plan as its equivalence control.
- `docs/emission_plans/*.json`, `docs/window_probe/*`: plans and probe reports cited by their docs.
- The study scripts (`scripts/study_*.py`, `scripts/replay_packet_overlap.py`, `scripts/measure_packet_grandchild_bank.py`, `scripts/probe_packet_windows.py`, `scripts/attribute_kernel_gap.py`, `scripts/capture_public_kernel.py`): each is the reproduction path of a study. A short `scripts/README.md` index (there are 109 entries in `scripts/`, 103 of them Python files, and no index) would help more than moving them.

## Order of work, if accepted

1. Make the identical `TRACE_ANALYSIS_ROOT_CAUSE.md` pair a single file. This is mechanical.
2. Archive the root artifacts that have no inbound references, with an index.
3. Add status lines to the early plans, checked against the code. Then archive them.
4. Split the CLAUDE.md option reference and the EMISSION_STRUCTURE_MODEL Stage 1 log, keeping redirecting anchors.

Run a link check after each step.
