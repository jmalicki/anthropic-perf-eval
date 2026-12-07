# Sparse screening of full native FLOW choices

The full reserve exports for the ordinary 883 plan contain 124 two-arm
Boolean select/FMA groups on one unit-capacity FLOW resource. A
selected group changes which FLOW issues are provable and can tighten
FLOW clock windows. In this model the strongest resulting
single-group service bound stays too low to improve the existing
unconditional path floor.

| Full reserve model | Result |
| --- | ---: |
| Implementation groups screened and completed | 124 / 124 |
| Complete implementation arms | 248 |
| Groups that make an additional FLOW interval compulsory in an arm | 124 |
| Groups that tighten a release or tail of a possible FLOW interval | 124 |
| FLOW intervals compulsory with no selected arm | 469 |
| Maximum compulsory FLOW intervals in one arm | 470 |
| Best FLOW service floor using only common intervals | 492 |
| Greatest upper bound on an arm's FLOW service floor | 494 |
| Existing unconditional makespan path floor | 880 |
| Greatest absolute makespan path floor under one arm | 880 |
| New guarded or unconditional rows | 0 |
| Construction work units under the 4,000,000 limit | 3,842,543 |

All 248 guarded absolute path floors also stay at 880. The original and
screened full protobufs are byte-identical. The
unchanged native 883 tape also passed typed dataflow verification and
physical replay on both ABI images. The tape is the existing pinned
physical reference. [Per-group coverage](coverage.jsonl) · [Construction and physical receipts](receipt.json)

Both full arms return a feasible 883-cycle incumbent and a bound of 880
under the same requested budget of 2.0 deterministic units. Each consumed
2.112791 reported deterministic units and returned the same assignment,
with all hinted values preserved. The proof adds no rows and excludes no
schedules on this full source.

## Proof and construction cost

A single source traversal collects the unconditional difference graph,
guarded clock rows, presence implications and actual FLOW intervals.
The exported hint serves only as a reweighting potential. The diagnostic
checks each unconditional difference edge against it before using
nonnegative shortest paths to compute shared releases and tails.

Each case follows presence implications from its own exactly-one choice.
It checks indexed clock rows and propagates improvements from the new
edges into the shared labels. An arm can change a FLOW interval's
presence, tighten a clock window, or do both. The proof charges each
unit interval once. Other implementation groups and independent
instruction mode choices retain their uncertainty.

For any candidate unit FLOW window, consider its unchanged compulsory
intervals. If at least one qualifies, their service is already included
in the common optimum. Each changed or newly compulsory interval can
increase that window's floor by at most one. If none qualifies, the
window is bounded by recomputing service on just the changed and newly
compulsory intervals. These two bounds prove an upper bound on every
screened arm's service certificate. The analysis prices a complete
cohort only if its upper bound exceeds the unconditional path floor.
This scopes the exclusion to a single-group certificate under the
proved difference paths and presence facts.

The diagnostic retains independently completed partitions if a later
case exhausts the construction budget. At a 3,800,000-unit limit it
screens all groups and retains 25 complete partitions from the same
full model. A positive prefix control appends the three proved private
child-staging rows after an independent later choice exhausts its budget.
The two reduced child-staging controls complete at 21,729
and 21,852 units. They recover the original native guarded bounds
38 and 36, and 45 and 50, with common floors of 36 and 45 respectively.
Their three added inequalities match the native #872 exports.
[Native guarded FLOW controls](../native-guarded-flow/README.md)

## Reproduce

Use the public API export audit in the native guarded FLOW study to
generate the full input. Set `FULL` to its original `model.pb`,
with SHA-256 `ef502c987c432457e1b2f676d18f2b86905951070e0beb2ecee50f79cc794835`.
Set `PRIVATE` and `RETAINED` to the reduced open baselines, models 004
and 007 from that study.

```sh
python -m scripts.research.sparse_flow_service "$FULL" --output-model "$OUT/full-screened.pb"
python -m scripts.research.sparse_flow_service "$FULL" --work 3800000
python -m scripts.research.sparse_flow_service "$PRIVATE"
python -m scripts.research.sparse_flow_service "$RETAINED"
PYTHONPATH=.:packages/cpsat_lab python -m scripts.research.sparse_flow_compare \
  "$FULL" "$OUT/full-screened.pb" "$OUT/matched" --budget 2
```
