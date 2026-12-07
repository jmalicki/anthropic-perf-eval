# Combine original linear row sides

Use `add_linear_aggregation` when you have a particular nonnegative integer combination of original CP-SAT linear inequalities. Each `LinearRowSide` selects an original constraint index, its `"lower"` or `"upper"` side, and an integer weight that defaults to one.

```python
from ortools.sat.python import cp_model

from cpsat_lab import LinearRowSide, add_linear_aggregation

model = cp_model.CpModel()
x = model.new_int_var(0, 10, "x")
y = model.new_int_var(0, 10, "y")
enabled = model.new_bool_var("enabled")

lower = model.add(2 * x + 2 * y >= 5).only_enforce_if(enabled)
upper = model.add(y <= 1)
result = add_linear_aggregation(
    model,
    sides=[LinearRowSide(lower.index, "lower"), LinearRowSide(upper.index, "upper", 2)],
)
```

Orienting the upper side as `-y >= -1` gives the weighted sum `2x >= 3`. Every possible value of the left-hand side is divisible by two. Dividing its coefficients by two and rounding the lower bound up gives `x >= 2` when `enabled` holds. The same rounding rule applies to negative bounds.

The tool selects the outer endpoint of the requested side, including when a linear domain has holes. It retains the whole original domain on the original row. Repeated terms cancel using exact Python integer arithmetic. A zero weight contributes no terms or guards. The signed enforcement literals from all positive-weight premises become a conjunction on the appended row. Existing model assumptions remain in place, and the proof treats row guards as authoritative regardless of those assumptions.

The result contains a private `CpModelProto` with the original objective, hints, variables, and rows plus the implied inequality. Its report records the source digest, one record per positive-weight side, the combined guards, the unrounded sum, the GCD divisor, and the appended constraint index with its rounded terms and bound. Term pairs use original variable indices.

The tool requires at least one positive weight, finite selected endpoints, and compatible enforcement literals. It rejects an out-of-range final coefficient or bound and any source or augmented proto that fails CP-SAT model validation. Intermediate sums can exceed 64 bits because the combination and rounding use exact integers. If all coefficients cancel, the appended row is the resulting constant inequality under the same guards.
