# What earlier CP-SAT reductions established

This review compares the research tips below with `origin/main` at `ccc62324c`.
Results are from the cited studies. Some objects exist only in local Git history.
Use `git show REV:path` to inspect them where available.

## What reached main

- **Lane compaction.** `perf/cpsat-memory-skew` points to `380599675`, the first
  commit of #945. The tip has no additional memory patch. Main includes the
  follow-ups and test fixes. On the shaped four-round, batch-64 instance,
  [compacting an already sorted model](../CPSAT_LANE_MODEL.md) reduced presolved
  rows from 15,415 to 11,991 while keeping the same assignments. Peak RSS in
  the eight-worker runs was 1.90 and 1.89 GB. Sorting accounts for the lane
  symmetry reduction.
- **Hints and restricted windows.** #941 and #942 corrected coarse bucket
  lengths and ALU constant accounting. In [#943, section 4](cpsat-search-diagnosis.md),
  the coarse windows at margin eight still excluded 23 of 290 issue dates
  from a 40-tick solution. The no-scratch hint pipeline reached 40 in
  2.74–3.16 deterministic units against 1.06–1.13 for the single solve.
  Neither experiment justifies an exclusion in the unrestricted scheduler.
- **Certified count bounds.** [The existing implementation](count_bounds.md)
  folds proved site exclusions and count ranges into a separate Stage 2.
  Its compiler path through `solver/count_bounds/from_ssa.py` refuses features
  outside the scheduler projection, including free ConstChoice and lane
  shifting. The [decomposition study](general_decomposition_method.md), row C4,
  gives a counterexample to the older cohort rule that charged a setup when
  any member might need it. Charge it when an actual reader requires it.

## What remained on research branches

| Branch and tip | Evidence and scope |
|---|---|
| `study/astra-902-frontier-plan` · `2a38b495e` | The proposal and two capture audits stayed on the branch. Main summarized the design in [Architecture](../ARCHITECTURE.md) at `c0c65011d`. A conflict returned to the planner must retain all boundary assumptions needed to prove it. General feedback remains a design goal. |
| `pilot/l4-presolve` · `a6bd91a56` | The packet pilot's `scripts/pipeline/presolve.py` checked global eligibility. Its exclusions depended on fixed interfaces or surrounding placements. In `docs/studies/pipeline-presolve/presolve.log`, the two count-only classes of 30 and 2 sites split into singletons once timing entered the model. A shared resource profile alone cannot justify exchanging scheduled sites. |
| `probe/dense32-witness` · `24dcb0069` | The original cut omitted setup and a late reader. The corrected `dense32w` charges setup once and validates a placement at 718 local ticks under the pinned 902 background. The FLOW-form count still spans 0–30. [Main records the result](general_decomposition_method.md) in section 8. |
| `research/dense32-count-bounds` · `f1123bfdf` | The branch carries the same corrected instance (Git blob `1b8bb829f`), its witness and a broader check in `docs/research/general_method_checks/dense32w.py`. Its three uniform assignments in the relaxation at 718 witness both endpoints of all 96 site literals and nine counts. Intermediate values and detailed schedules remain open. This is a useful negative control for stronger deductions. |
| `research/cpsat-staged-cutoff` · `07c395622` | Main includes [unit-window covers](../../packages/cpsat_lab/docs/window-cover.md). The branch additionally derives endpoint projections and guarded service windows. Its `staged_cutoff.py` reconstructs a relaxation from source rows and reruns the infeasibility check at horizon H before returning a floor of H+1. A surviving projected assignment supplies no native incumbent. |
| `feat/const-alt-dominance` · `f90798a73` | #329 merged the [CA1 and CA2 proofs](../DOMINANCE_PRUNING.md), while the Rust enumeration and subset filter stayed on the branch. The zero operand matters. Ignoring it can raise an optimum from two ticks to three. Main's `emit_const_choice` still requests at most two ready ALU recipes. #949 concerns the greedy resolver. A dominance swap preserves a replacement schedule and can change the selected literal. |

For a new implication, compare the same original decisions at the same horizon
before and after root propagation. Then measure [paired proof effort](formulation-strength.md)
with equal deterministic budgets. A smaller model, a narrower marginal domain
and a cheaper proof are three separate observations.
