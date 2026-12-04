# One AllDifferent for optional unit FLOW

Native FLOW has one integer issue slot per tick. Each present interval starts at an integer clock and occupies one tick. Therefore the capacity-one cumulative and a no-overlap constraint over exactly the same intervals both require distinct starts among the present intervals. [OR-Tools 9.15 constraint definitions](https://github.com/google/or-tools/blob/v9.15/ortools/sat/cp_model.proto)

The rewrite gives each optional interval one integer variable. If its original signed presence is true, the variable equals its original affine start. Otherwise it equals a private sentinel outside the entire active start envelope. Mandatory starts appear in the same `AllDifferent` directly. Every original assignment has exactly one extension under the two complementary channel rows. The extended values are all distinct exactly when the present starts are distinct. This argument covers aliased issue clocks and leaves each inactive interval’s original clock free.

The source must have one unguarded `cumul_flow` with capacity one, distinct interval IDs, constant unit demands and durations, and constant or single-variable affine starts with end equal to start plus one. Each optional interval has one existing Boolean presence, which may be negated. Unsupported structures and arithmetic ranges fail closed. Replacement mode clears only that cumulative and exact unguarded duplicate `NoOverlap` payloads. Original rows keep their indices, including every interval row. The rewrite copies the original domains, objective and hints, then extends the hint when it determines the optional projection.

## Archived models

| Source | FLOW events | Optional | Direct active start envelope | Added variables | Added rows |
| --- | ---: | ---: | --- | ---: | ---: |
| Three rounds, batch 32 | 34 | 34 | 0–74 | 34 | 69 |
| Native 883 control | 882 | 289 | 0–12,016 | 289 | 579 |

Each source has one equivalent unguarded `NoOverlap`, so replacement neutralizes two source rows in each case. The enumerative test checks both variants against every feasible original assignment of a small model with affine starts, shared clocks, both guard polarities, and an inactive clock whose value varies freely. It also checks the complete backend-replayed 54-cycle assignment from the reduced archive against the new rows in both variants. [Reduced archive](../cpsat-lab-three-round/README.md) · [Full archive](../native-proof-strength/README.md)

OR-Tools 9.15 can expand small AllDifferent domains and otherwise has a bounds propagator for the integer expressions. The full source has over 10 million event/value pairs if each original clock hull is enumerated, and 882 expressions exceed the default cut-size setting of 64. The full comparison uses the root stopping stage with the ordinary expansion policy. [Expansion rules](https://github.com/google/or-tools/blob/v9.15/ortools/sat/cp_model_expand.cc) · [Bounds loader](https://github.com/google/or-tools/blob/v9.15/ortools/sat/cp_model_loader.cc) · [Parameter defaults](https://github.com/google/or-tools/blob/v9.15/ortools/sat/sat_parameters.proto)

## Reduced optimization

All nine runs proved the original optimum of 54 cycles. The table reports consumed deterministic units under the budget of three per arm.

| Seed | Original | Add AllDifferent | Replace FLOW rows |
| --- | ---: | ---: | ---: |
| 0 | 1.578333 | 1.036703 | 1.292228 |
| 1 | 1.198168 | 0.711589 | 1.874445 |
| 2 | 0.610877 | 2.377035 | 1.128130 |

Adding AllDifferent reduced the proof effort for seeds 0 and 1 and increased it for seed 2. Replacement improved on the original for seed 0 and took more deterministic effort for seeds 1 and 2. [Raw reduced results](reduced.jsonl)


## Full native root

The seed-zero root comparison used a three-unit deterministic budget per arm. All arms reported the 883-cycle incumbent, lower bound 880, and makespan domain [880, 12027]. The table sums reported marginal domain sizes over the same 882 original FLOW clocks. Auxiliary projection variables are excluded from the count.

| Arm | Original FLOW clock values reported | Consumed deterministic units |
| --- | ---: | ---: |
| Original | 1,351,279 | 3.000452 |
| Add AllDifferent | 606,344 | 3.000290 |
| Replace FLOW rows | 608,709 | 3.000963 |

The two AllDifferent arms reported about 55% fewer FLOW clock values in aggregate. The root observations leave the makespan bound at 880. [Raw full-root results](full-root.jsonl)


## Compare projected counts with CP-SAT Lab

Use the same original decision names in both models. CP-SAT Lab's root feasibility probe supports a full-match expression for an exact named set. In a returned between-arm comparison, `baseline_values` and `candidate_values` sum the per-clock cardinalities, and `baseline_values - removed_values` counts values shared at the same clock.

```python
import re

from cpsat_lab import compare_models

project = "|".join(re.escape(name) for name in sorted(clock_names))
result = compare_models(baseline, candidate, stage="root", project=project)
counts = result.report.get("between_arms", {}).get(project)
if counts is not None:
    shared_values = counts["baseline_values"] - counts["removed_values"]
```

Use `compare_domains` for two existing mappings of original names to inclusive interval endpoints. The table above uses optimization-root responses with the objective and hint retained. It stores total counts and domain hashes, so an exact intersection requires capturing the per-clock interval endpoints.

## Reproduce

Run from the repository root with OR-Tools 9.15.6755 under solver slot S. The three arms in each run use one worker, randomized search with matched seeds, and zero gap limits.

```sh
export PYTHONPATH=packages/cpsat_lab:.
study=docs/research/native-flow-alldiff
reduced=docs/research/cpsat-lab-three-round/native-model.pb.gz
full=docs/research/native-proof-strength/native-control.pb.gz
python "$study/study_flow.py" "$reduced" --budget 3 --seeds 0 1 2
python "$study/study_flow.py" "$full" --root --budget 3
```
