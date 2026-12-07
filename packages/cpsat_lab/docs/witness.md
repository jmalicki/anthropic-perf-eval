# Check a surviving value

`probe_value` runs one bounded feasibility solve with a named decision pinned to a specific value. Use it when a value survives the domain profiler and you want to know whether some full assignment can realize it. It accepts the same live models, protobufs, bytes, and binary file paths as `compare_models`.

```python
from cpsat_lab.witness import probe_value

model = "models/baseline.pb"
impossible = probe_value(model, "served", 3)
possible = probe_value(
    model,
    "served",
    2,
    project=r"accepted_\d+",
    fix={"accepted_0": 1},
    upper={"served": 2},
)
```

From the package root, generate `models/baseline.pb` with `python examples/service_capacity.py --export models`. Its reported presolve domain includes `served = 3`. Pinning that value yields `INFEASIBLE` because each of two teams can serve at most one job. Pinning `served = 2` with the listed conditions yields a feasible witness with two accepted jobs, including job zero. [Service capacity example](../examples/service_capacity.py)

| `outcome` | CP-SAT `status` | Interpretation |
| --- | --- | --- |
| `feasible` | `FEASIBLE` or `OPTIMAL` | CP-SAT found a completion. `witness` maps the target, all named probe variables, and all explicitly projected variables to values from that completion. |
| `infeasible` | `INFEASIBLE` | CP-SAT proved that the full probe admits no completion. `witness` is `null`. |
| `unknown` | `UNKNOWN` | The solve finished without resolving feasibility under the supplied limit. `witness` is `null`. |

The probe uses a private feasibility copy and removes the integer objective and solution hint in the same way as `compare_models`. An objective with a restricted domain or floating-point coefficients requires an explicit feasibility export. `fix` adds equalities and may include the target with the same value. `upper` adds inclusive upper bounds. The optional `project` argument accepts a full-match regular expression or a sequence of distinct expressions. Each expression must select at least one variable, and each reported name must be nonempty and unique in the input. The solve uses one worker and seed zero. `deterministic_budget` defaults to 8, and the report includes `deterministic_time` as measured by the solver.

The JSON-compatible report contains the original input's `sha256`, `ortools_version`, solver `parameters`, `variable`, `value`, effective `fixes`, `upper`, and `projections`. Check a feasible projected witness by matching the input digest and replaying all returned assignments together on the same input with the same upper bounds. The replay can use a separate, larger deterministic budget if needed.

```python
replay = probe_value(
    model,
    possible["variable"],
    possible["value"],
    fix=possible["witness"],
    upper=possible["upper"],
)
assert replay["sha256"] == possible["sha256"]
assert replay["outcome"] == "feasible"
```
