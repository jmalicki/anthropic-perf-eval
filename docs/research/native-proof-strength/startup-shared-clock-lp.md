# Shared-clock mode rows close all three five-tick static LP decisions

The five-tick startup projections at H882 require net arithmetic service of
at least 151 to support the three delayed-LOAD branches. Adding 165
equivalent shared-clock equalities to each local-issue formulation gives
exact static LP bounds below 151 in all three cases. The original archived
integer projection witnesses still satisfy the strengthened models.
The checker binds the input to the original native source digest and
reconstructs the threshold as `52655 − 60*874 − 64` from the compulsory
work, middle capacity and drain bound.

| Minimum `c1` date | Minimum K | Exact local-issue LP | Exact LP with shared clocks | Archived integer optimum |
| ---: | ---: | ---: | ---: | ---: |
| 3 | 0 | 6851/41 | 150 | 146 |
| 2 | 2 | 174 | 150 | 139 |
| 1 | 4 | 179 | 295/2 | 143 |

The local-issue formulation uses the `joint` arm, which adds per-interval
telescope, total-presence, and optional-block inequalities. [Local-issue ablation](startup-static-lp.md)
Every branch retains the original projection limit of five optional vectors.

## What the shared rows say

Each of 33 source clocks controls either two complementary encoding arms
or three arms in an original unconditional one-hot row. These arms all refer
to the same clock. The independent local-issue inequalities can let the
projected date mass be absent from its active mode or charged to more than
one mode at the same date. The new rows conserve that mass.

```text
sum(issue[clock,arm,t] for arm in source_modes[clock])
    = le(clock,t) - le(clock,t-1)
```

Here `le(clock,t)` is the existing projection literal that the source clock
is at most t. The checker verifies original arm exclusivity, complete
projected arm coverage, identical date endpoints and the original
issue-channel clauses. Every integer date chooses exactly one issue arm
at that date, so all 165 equalities preserve the integer projection.
The checker inserts the rows without introducing variables. It supplies
neither the archived integer optimum nor the 151 decision threshold to the
static LP.

The primary local-only point violates 37 of the 165 equalities with
total absolute residual 5206/369. For example, the two arms of `c4` have
half a unit missing at tick 0 and half a unit in excess at tick 4.
The exact LP upper bound of 150 is enough to exclude a score of 151.

Each bound comes with a complete rational feasible point and
rational nonnegative dual row multipliers. The checker computes the
remaining objective residual over the Boolean box using exact arithmetic.
The point and bound agree in all six LP arms. Tightened GLOP iteration
counts were 1,593, 1,677 and 2,398, respectively, with one worker,
seed zero, four deterministic units and a 20,000-iteration limit.
These are explicit static relaxations of the five-tick projections.
The native optimizer's generated internal LP and full scheduling decision
are separate.

## Reproduce

From the repository root, use the project OR-Tools environment and
`PYTHONPATH=packages/cpsat_lab:.`. Replay checks all primal and dual
certificates without solver search.

```sh
study=docs/research/native-proof-strength
PYTHONPATH=packages/cpsat_lab:. python "$study/startup_shared_clock_lp.py" \
  "$study/native-control.pb.gz" "$study/startup-shared-clock-lp.json.gz" --check
```

To regenerate the [static receipt](startup-shared-clock-lp.json.gz), supply
a fresh receipt path and replace `--check` with `--budget 4`.

## Matched CP-SAT probes

Both threshold-constrained optimization arms retain the original five-tick
maximization objective and the K≤5 row. They use the branch with `c1≥3`,
`K≥0` and the source-derived net service floor of 151. The base uses the
original clauses. The strengthened arm adds the local-issue and shared-clock
rows together. Both use one worker, seed zero, linearization level 2, two
deterministic units and a 300-second wall-clock backstop. The driver first
requests a root stop in both arms and runs a matched full-search pair if
either root probe leaves the threshold unsettled.

| Stop policy | Formulation | Status | Deterministic units | Branches | Conflicts | LP iterations |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| Root | Base | UNKNOWN | 0.036160 | 1,854 | 0 | 432 |
| Root | Local and shared rows | UNKNOWN | 0.038395 | 1,940 | 0 | 399 |
| Search | Base | UNKNOWN | 2.000062 | 11,727 | 3,104 | 74,501 |
| Search | Local and shared rows | INFEASIBLE | 0.099045 | 7,736 | 52 | 2,181 |

Normal search with the combined rows proves the five-tick threshold
infeasible within the budget. The comparison changes both row families
together. Both arms use the same source objective, and both requested
root stops return UNKNOWN. [Matched CP-SAT receipt](startup-shared-clock-decision.json.gz)

```sh
study=docs/research/native-proof-strength
scratch=$(mktemp -d)
PYTHONPATH=packages/cpsat_lab:. python scripts/build_slot.py run --slot S \
  --who startup-shared-clock-decisions --purpose 'Matched startup threshold probes' --minutes 2 -- \
  python "$study/startup_shared_clock_lp.py" "$study/native-control.pb.gz" \
  "$scratch/decisions.json.gz" --decision --budget 2
```
