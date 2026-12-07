# Deterministic proof effort

`compare_proof_effort(baseline, candidate, *, deterministic_budget=8, random_seed=0)` runs both inputs with one worker, the same signed 32-bit integer seed (zero by default), and the same finite, positive deterministic budget per arm. It uses each model's original objective, constraints, assumptions, decision strategies, and hints. An arm can be a live `CpModel`, a protobuf `CpModelProto`, serialized protobuf bytes, or a path to a binary model.

Provide two models of the same instance and use the same assumptions and objective units. Both arms must be feasibility models or encode the same objective direction. The library checks the direction in the input models. Establish equivalence of the formulations separately, including any objective-domain restrictions. Keep hints and decision strategies equivalent if the experiment isolates a formulation change. Differences in those inputs can also change search effort.

Run this example from the package source directory with `cpsat-lab` installed.

```python
import json

from cpsat_lab.proof import compare_proof_effort
from examples.service_capacity import build

result = compare_proof_effort(
    build(expose_capacity=False),
    build(expose_capacity=True),
    deterministic_budget=1,
)
print(json.dumps(result, indent=2))
```

Both service capacity models attain and prove the same maximum of two jobs. The candidate adds an implied upper bound. On this small instance both solves can finish during presolve. [Service capacity example](../examples/service_capacity.py)

## Diagnose a persistent optimality gap

Treat failure to close a reproducible optimization gap as a formulation bug to investigate. For minimization, record the best feasible objective and the strongest justified lower bound on the same set of choices. A weak lower bound can leave inferior implementations in search. A strong lower bound can also coexist with difficulty finding a schedule that attains it. Measure both outcomes at matched deterministic budgets.

Reduce the instance until the gap reproduces. Compare a cold open solve with the individually forced implementations. Charge any solve used to supply a hint when comparing combined strategies. Identify a resource or dependency fact that the open formulation misses, derive it from the original constraints, and measure the effect of exposing it. Keep the choices open for that comparison. Record static proof work separately from solver deterministic time and replay a new contender on the physical machine where one exists.

In the [staged compiler case](../../../docs/research/r7-sibling-carrier/proof-gap.md), an unconditional bound closed most of the reported gap while leaving the incumbent unchanged. Expressing the bound for each implementation also improved the incumbent and proved optimality.

## Reading the report

The report includes the OR-Tools version, explicit solver parameters, objective sense, and requested budget. Each arm identifies its input bytes by SHA-256 and reports the solver status, deterministic time consumed, branches, conflicts, binary and integer propagations, LP iterations, restarts, and `objective_kind` (`integer`, `floating_point`, or `none`). The counters are the values in CP-SAT's public response, not a trace of search decisions. Equal branch counts do not establish that the solver made the same decisions, and counter differences alone do not establish a speedup. Presolve can finish a model before search, leaving search counters at zero. Deterministic time includes presolve. CP-SAT checks its limit at intervals, so reported consumption can slightly exceed the requested budget. Compare results using the same solver version, parameters, and execution environment. [CP-SAT parameters](https://github.com/google/or-tools/blob/v9.15/ortools/sat/sat_parameters.proto)

| Arm status | Incumbent | Best objective bound |
| --- | --- | --- |
| `OPTIMAL` or `FEASIBLE` with an objective | Value of the returned solution | Final bound in the input objective's units |
| `UNKNOWN` with an integer objective | `null` | Latest finite bound reported through the bound callback, or `null` if no such bound was observed |
| `UNKNOWN` with a floating-point objective | `null` | `null` |
| `INFEASIBLE` or any feasibility solve | `null` | `null` |

The bound is a lower bound for minimization and an upper bound for maximization. A tighter bound moves up for minimization and down for maximization. A zero observed through the callback is a valid reported value. An `OPTIMAL` status for a feasibility model indicates a witness. Invalid inputs raise an error. [Response fields and statuses](https://github.com/google/or-tools/blob/v9.15/ortools/sat/cp_model.proto)

For a floating-point objective, `objective_scaling_exact` records whether OR-Tools reports that its internal integer scaling was exact. The field is `null` when scaling information is unavailable or the objective is integer or absent. OR-Tools can return `OPTIMAL` after optimizing a scaled approximation with an open gap in the original objective. Assess floating-point runs using the incumbent and corrected final bound together, at the precision required by the experiment. [OR-Tools floating-point objective postprocessing](https://github.com/google/or-tools/blob/v9.15/ortools/sat/cp_model_solver.cc#L2450-L2507)

Compare deterministic effort to completion when both arms establish the same result. If a solve exhausts its budget, compare the incumbent and bound at that budget. To study progress over several budgets, rerun the pair from the original snapshots at each budget. A run interrupted by an external wall-clock backstop is incomplete. Record its consumed deterministic time when available.
