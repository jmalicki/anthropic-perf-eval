# Discover capacity-derived delays

Two production stations can each delay downstream work. A dependency path tells you when a single job could start. If several jobs have to pass through a station with one slot, the last of them must start later. A minimum delay proved for that station becomes an ordinary precedence for the next station.

`discover_resource_lags` takes the original CP-SAT model, an ordered shortlist of source clock pairs, and the indices of cumulative constraints to inspect. Use `-1` as the endpoint for time zero. Optional signed Boolean literals describe assumptions shared by all steps. A step proved under assumptions is valid only when those assumptions hold.

```python
from cpsat_lab import discover_resource_lags, replay_resource_lags

result = discover_resource_lags(
    model,
    anchor_pairs=[(arrival.index, handoff.index), (arrival.index, end.index)],
    resource_rows=[first_station.index, second_station.index],
)
evidence = replay_resource_lags(model, steps=result.steps)
for witness in evidence:
    print(witness.step, witness.capacity, witness.jobs)
```

At each pair the routine searches release and tail thresholds for mandatory unit issues on each resource. It keeps an improvement and revisits the shortlist until it converges or reaches the supplied `max_passes` or `max_resource_checks`. The count of resource checks measures this algorithm's work. The routine calls no optimizer. A truncated search still returns a replayable proof prefix. Convergence is relative to the supplied anchors, resources and supported constraint forms.

A witness counts distinct unit-duration, unit-demand intervals on one unconditional cumulative with positive constant capacity. Both endpoints of a counted interval have a supported time expression. Paths use source domains, applicable sides of linear differences, bounds from maxima and previously proved lags. Other constraints can still strengthen the true optimum. The two-station example in the tests has a dependency path of length eight. Counting jobs at just the second station proves nine. Using both stations proves ten. [Executable example](../tests/resource_lag_cases.py)

To carry the checked intermediate steps through ordinary dependencies to another endpoint, call `resource_lag_bound(model, before=-1, after=end.index, guards=guards, steps=result.steps)`. It returns the derived lower bound on the clock difference and the replayed witnesses. An empty step sequence measures the supported path bound before resource deductions. Under a selector, add the resulting bound with that same guard. Separate arms must each replay against the original model. [Compiler experiment](../../../docs/research/r7-sibling-carrier/proof-gap.md)

## Price a choice without enumerating all combinations

For a proposed window bounded by `before + release` and `after - tail` inclusive, call `price_unit_window(model, before=..., after=..., resource_row=..., release=..., tail=..., exactly_one=[...])`. Each entry in `exactly_one` is the index of an unguarded exactly-one row. The result contains the common interval IDs and extra interval IDs for each literal in each group. A supported job that appears in every arm of a complete group counts toward the common jobs. Each extra job is assigned to at most one group. Consequently the selected counts can be summed even when jobs have multiple enabling conditions. When several groups could receive credit for a job, their input order can affect the strength of the resulting inequality.

For a particular selection let `n` be the common count plus the lengths of the selected extra lists. Then `capacity * (after - before - release - tail + 1) >= n`. The certificate requires a positive count in every covered selection. This matters because an empty window can have a negative signed span. Examining groups independently can miss a job that becomes compulsory only under a joint choice. The library checks a proposed window on the open model and under each single group's arms. Sampling a few complete implementations may suggest a window but does not prove any of its prices.

The certified price's `linear_bound()` returns coefficient pairs in source variable coordinates and an inclusive integer lower bound. Append this row to the same open model to expose the deduction to CP-SAT. It incorporates negative selection literals, folds each group's minimum cost into the constant, and divides out a common factor using integer ceiling on the lower bound.

The source model is preserved throughout. For a diagnosis on a real compiler export, compare the checked inequalities with the bound CP-SAT obtains under a matched deterministic budget. [Native application and solver measurements](../../../docs/research/resource-lag-closure/README.md)
