# Implied unit-window capacity

A cumulative constraint with constant capacity `C` allows at most `C` units of demand per integer tick. Each present duration-one, demand-one interval uses one tick. Across a half-open window `[s, t)`, every subset of those intervals satisfies

```text
sum(present(i) and s <= start(i) < t for i in subset) <= C * (t - s)
```

Use this when a local probe identifies a subset that would overload a window if every member were present and scheduled inside it. Pass the original cumulative constraint index, the selected original interval constraint indices, and the window. For example, three potential unit events are enough for a cover over two ticks on a capacity-one resource.

```python
from cpsat_lab import add_unit_window_cover, compare_models

cut = add_unit_window_cover(
    "original.pb",
    cumulative=source_cumulative_index,
    intervals=source_interval_indices,
    window=(0, 2),
)
print(cut.report)

observation = compare_models(
    "original.pb", cut.model, project="makespan", stage="root", deterministic_budget=1,
)
```

The helper checks that each selected member occurs once in an unguarded cumulative with nonnegative constant capacity. Each member must have constant demand and duration one. Its end must be structurally equal to its start plus one, and the start must be constant or single-variable affine. An interval may be required or have one signed presence literal. Unselected members retain their original representation in the cumulative. [OR-Tools cumulative and interval definitions](https://github.com/google/or-tools/blob/v9.15/ortools/sat/cp_model.proto)

Each selected interval contributes exactly when it is present and its start is in the window. Original start domains can make a contribution constant or reduce it to the original presence literal. Other contributions use one new Boolean with reified clock domains and the original presence guard when applicable. The single added capacity row sums those contributions. Each original feasible assignment has a unique extension because the new Booleans are fully determined and the capacity row is implied. The model's original constraints, variable domains, indices, objective, and hints are preserved.

The audit report includes the input digest, original cumulative index, window, slot capacity, and appended linear row index. Its `contributions` map gives each selected interval's Boolean constant or signed protobuf literal. Negative literals use the protobuf encoding `-variable_index - 1`.
