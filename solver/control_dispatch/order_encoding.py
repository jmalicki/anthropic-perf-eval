"""Decide a fixed regional horizon with issue-slot and by-tick Boolean variables."""

from collections import defaultdict
from math import isfinite

from ortools.sat.python import cp_model

from .boundary import check
from .clock_windows import calendars, close_paths


def decide_slots(arm, capacities, *, horizon, budget):
    """Exact unit-issue encoding with the same releases, tails and difference edges.

    at[j,t] charges capacity once, while by[j,t] states that the issue has
    occurred by tick t. A lag from a to b imposes by[b,t] => by[a,t-lag].
    This also represents zero and negative lags such as adjacent case ticks.
    """
    if type(horizon) is not int or horizon <= 0 or not isfinite(budget) or budget <= 0:
        raise ValueError("expected positive horizon and deterministic budget")
    lo, hi = close_paths(arm, *calendars(arm, horizon, horizon))
    if any(l > u for l, u in zip(lo, hi, strict=True)):
        return {"status": "INFEASIBLE", "reason": "empty issue window", "deterministic": 0.0}, None

    model = cp_model.CpModel()
    by = []
    demands = defaultdict(list)
    at = []
    for i, (l, u) in enumerate(zip(lo, hi, strict=True)):
        occurs = {t: model.new_bool_var(f"at_{i}_{t}") for t in range(l, u + 1)}
        model.add_exactly_one(occurs.values())
        cumulative = {}
        previous = 0
        for t, event in occurs.items():
            for resource, quantity in arm.graph.demands[i]:
                demands[resource, t].append(quantity * event)
            if t < u:
                flag = event if t == l else model.new_bool_var(f"by_{i}_{t}")
                if t > l:
                    model.add(flag == previous + event)
                cumulative[t] = previous = flag
        by.append(cumulative)
        at.append(occurs)

    def by_tick(i, t):
        if t < lo[i]:
            return False
        if t >= hi[i]:
            return True
        return by[i][t]

    for a, b, lag in arm.graph.edges:
        # Before lo[b] the implication is vacuous. The test at hi[b] also
        # covers all subsequent thresholds because by[a,*] is monotone.
        for t in range(lo[b], min(hi[b], hi[a] + lag - 1) + 1):
            early, prereq = by_tick(b, t), by_tick(a, t - lag)
            if early is not False and prereq is not True:
                model.add_implication(early, prereq)
    for (resource, _), terms in demands.items():
        model.add(sum(terms) <= capacities[resource])

    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    if status == cp_model.MODEL_INVALID:
        raise ValueError(solver.response_proto.solution_info)
    result = dict(
        status=solver.status_name(status),
        horizon=horizon,
        deterministic=solver.response_proto.deterministic_time,
        branches=solver.num_branches,
        booleans=len(model.proto.variables),
        rows=len(model.proto.constraints),
    )
    if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        return result, None
    dates = [next(t for t, event in row.items() if solver.value(event)) for row in at]
    check(arm, dates, horizon, capacities)
    return result, dates
