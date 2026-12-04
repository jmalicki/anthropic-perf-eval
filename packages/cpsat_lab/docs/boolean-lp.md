# Explicit Boolean LP diagnostic

Use `diagnose_boolean_lp` to test whether a fractional assignment explains a gap in a Boolean projection. The diagnostic builds a static relaxation from the serialized CP-SAT model and solves it with GLOP. CP-SAT constructs its own LPs during search. A witness from this diagnostic applies to the rows defined below.

## Row semantics

The supported variables are canonical Booleans and Booleans fixed to zero or one. The objective uses integer coefficients, unit scaling, and an integral offset. The builder rejects objective domains, floating-point objectives, and constraint types outside this table.

| CP-SAT source | LP rows |
| --- | --- |
| Unguarded `BoolOr` | The sum of its literals is at least one |
| Unguarded `BoolAnd` | Each literal equals one |
| Unguarded `ExactlyOne` | The sum of its literals equals one |
| Unguarded linear row with one domain interval | Keep every finite side |
| Linear row with one domain interval and one enforcement literal | Relax each finite side using its box-derived constant |
| Source assumptions | Fix each assumed literal to one |

A positive literal has value `x` and a negative literal has value `1−x`. Literal sums retain source multiplicities. For a guarded side `a·x ≤ u` with literal value `g`, the LP row is `a·x ≤ u + M(1−g)`, where `M = max(0, max_box(a·x)−u)`. A lower side is first multiplied by −1. This formula enforces the source side at `g=1` and allows every box point at `g=0`. Fixed variables contribute their fixed values to the box maximum.

## Exact checks

The result records the source SHA-256, GLOP status and iteration count, requested deterministic time and iteration caps, and rational certificates when available. Solver output is used to propose the certificates. `check_boolean_lp_point` recomputes every bound, row, and the objective with exact fractions, using the original variable order. Failed reconstruction leaves the point absent and reports the reason.

`check_boolean_lp_bound` checks the nonnegative rational multipliers in LP row order. Summing the weighted inequalities gives one inequality. Any difference between its coefficients and the objective is maximized over the original variable box. This accounting gives an exact upper bound for a maximization objective and an exact lower bound for a minimization objective. A checked point and directional bound with the same value prove the optimum of this static LP. A higher fractional value than the integer upper bound identifies an integrality gap for the specified rows. An infeasible status is solver metadata and carries no infeasibility certificate in this diagnostic.

## Example

Three binary decisions each conflict with the other two. Their integer sum is at most one. The explicit clause relaxation admits all three variables at one half.

```python
from ortools.sat.python import cp_model
from cpsat_lab import build_boolean_lp, check_boolean_lp_bound, check_boolean_lp_point, diagnose_boolean_lp

model = cp_model.CpModel()
a, b, c = [model.new_bool_var(name) for name in ("a", "b", "c")]
for x, y in ((a, b), (a, c), (b, c)):
    model.add_bool_or(~x, ~y)
model.maximize(a + b + c)

report = diagnose_boolean_lp(model, deterministic_budget=1, iteration_limit=100)
lp = build_boolean_lp(model)
assert check_boolean_lp_point(lp, report["point"]) == check_boolean_lp_bound(lp, report["bound_multipliers"])
assert report["exact_point_objective"] == "3/2"
```

The exact point has objective `3/2`. Multiplying the three pairwise inequalities by `1/2` proves the matching upper bound. A source model with auxiliary integers or constraints such as cumulative or interval constraints must first supply an explicit supported Boolean projection.
