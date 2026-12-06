"""Exact regional unit-issue scheduling with fixed exterior release/deadline constraints."""

from collections import defaultdict
from dataclasses import dataclass, replace
from math import ceil

from .schedule import IssueGraph


@dataclass(frozen=True)
class BoundaryArm:
    """Named issue clocks, a fixed-register dependency graph, and original boundary windows."""

    name: str
    names: tuple[str, ...]
    graph: IssueGraph
    release: tuple[int, ...]
    tail: tuple[int, ...]
    hint: tuple[int, ...]

    def __post_init__(self):
        if any(
            type(i) is not int or not 0 <= i < len(self.names) or type(deadline) is not int
            for i, deadline in self.graph.latest
        ):
            raise ValueError(f"{self.name}: invalid absolute issue deadline")

    def anchoring(self, pinned):
        """Pin selected issue clocks as an explicitly restricted timing control."""
        return replace(
            self,
            release=tuple(max(t, pinned.get(k, t)) for k, t in zip(self.names, self.release, strict=True)),
        )


def longest(arms, seeds, *, reverse=False):
    result = list(seeds)
    pairs = [(b, a, lag) if reverse else (a, b, lag) for a, b, lag in arms]
    for _ in range(len(result)):
        changed = False
        for a, b, lag in pairs:
            next_date = result[a] + lag
            if result[b] < next_date:
                result[b] = next_date
                changed = True
        if not changed:
            return result
    if any(result[b] < result[a] + lag for a, b, lag in pairs):
        raise ValueError("positive cycle in regional scheduling graph")
    return result


def bounds(arm, capacities):
    releases = longest(arm.graph.edges, arm.release)
    tails = longest(arm.graph.edges, arm.tail, reverse=True)
    causal = max(a + b for a, b in zip(releases, tails, strict=True))
    jobs = defaultdict(list)
    for r, t, demands in zip(releases, tails, arm.graph.demands, strict=True):
        for engine, units in demands:
            jobs[engine].append((r, t, units))
    result = {"precedence": causal}
    for engine, engine_jobs in jobs.items():
        capacity = capacities[engine]
        cohorts = defaultdict(list)
        for r, t, q in engine_jobs:
            cohorts[r].append((t, q))
        hist = defaultdict(int)
        floor = causal
        for r in sorted(cohorts, reverse=True):
            for t, q in cohorts[r]:
                hist[t] += q
            used = 0
            for t in sorted(hist, reverse=True):
                used += hist[t]
                floor = max(floor, r + t + (used - 1) // capacity)
        result[engine] = floor
    return result


def check(arm, dates, finish, capacities, pins=None):
    pins = pins or {}
    if len(dates) != len(arm.names) or any(
        not low <= tick <= finish - late for low, tick, late in zip(arm.release, dates, arm.tail, strict=True)
    ):
        raise ValueError(f"{arm.name}: boundary dataflow window violated")
    if any(dates[i] > latest for i, latest in arm.graph.latest):
        raise ValueError(f"{arm.name}: absolute issue deadline violated")
    if any(dates[b] < dates[a] + lag for a, b, lag in arm.graph.edges):
        raise ValueError(f"{arm.name}: a source scratch, memory or case-order edge was violated")
    if any(tick != pins.get(key, tick) for key, tick in zip(arm.names, dates, strict=True)):
        raise ValueError(f"{arm.name}: a pinned issue clock moved")
    used = defaultdict(int)
    for tick, demands in zip(dates, arm.graph.demands, strict=True):
        for engine, units in demands:
            used[engine, tick] += units
    if any(units > capacities[e] for (e, _), units in used.items()):
        raise ValueError(f"{arm.name}: physical issue capacity exceeded")


def solve_region(
    arms, capacities, *, horizon, budget, fixed=None, pinned=None, tie_issue=None, clock_cutoff=None, metrics=False
):
    """Minimize finish, optionally breaking ties on a shared issue clock.

    Clocks use source issue IDs and arm-specific constraints remain guarded.
    """
    from ortools.sat.python import cp_model

    names = [a.name for a in arms]
    if len(names) != len(set(names)) or (fixed is not None and fixed not in names):
        raise ValueError("invalid set of regional implementation choices")
    if type(horizon) is not int or horizon <= 0:
        raise ValueError("regional horizon must be positive")
    pinned = pinned or {}
    model = cp_model.CpModel()
    active = {arm.name: model.new_bool_var(arm.name) for arm in arms}
    model.add_exactly_one(active.values())
    finish = model.new_int_var(1, horizon, "region_finish")
    clock = {}
    floors = {}
    derived = {}
    cutoff_guard = None
    if clock_cutoff is not None:
        if type(clock_cutoff) is not int or not 1 <= clock_cutoff <= horizon or tie_issue is None:
            raise ValueError("a tagged clock cutoff must lie in the model horizon")
        if clock_cutoff < horizon:
            cutoff_guard = model.new_bool_var("within_clock_cutoff")
            model.add(finish <= clock_cutoff).only_enforce_if(cutoff_guard)
            model.add(finish > clock_cutoff).only_enforce_if(cutoff_guard.negated())
    for arm in arms:
        guard = active[arm.name]
        groups = defaultdict(list)
        demand_by_key = dict(zip(arm.names, arm.graph.demands, strict=True))
        if len(demand_by_key) != len(arm.names):
            raise ValueError(f"{arm.name}: duplicate issue ID")
        for key, demands in demand_by_key.items():
            if key not in clock:
                clock[key] = model.new_int_var(0, horizon - 1, key)
            issue = clock[key]
            box = model.new_optional_fixed_size_interval_var(issue, 1, guard, f"{arm.name}:{key}")
            for engine, weight in demands:
                groups[engine].append((box, weight))
        times = [clock[key] for key in arm.names]
        for key, issue, lo, tail in zip(arm.names, times, arm.release, arm.tail, strict=True):
            model.add(issue >= lo).only_enforce_if(guard)
            model.add(issue + tail <= finish).only_enforce_if(guard)
            if key in pinned:
                model.add(issue == pinned[key]).only_enforce_if(guard)
        for a, b, lag in arm.graph.edges:
            model.add(times[b] >= times[a] + lag).only_enforce_if(guard)
        for i, latest in arm.graph.latest:
            model.add(times[i] <= latest).only_enforce_if(guard)
        for engine, jobs in groups.items():
            boxes, demands = zip(*jobs, strict=True)
            model.add_cumulative(boxes, demands, capacities[engine])
        floors[arm.name] = bounds(arm.anchoring(pinned), capacities)
        model.add(finish >= max(floors[arm.name].values())).only_enforce_if(guard)
        if clock_cutoff is not None:
            from .clock_windows import clock_window_bound

            proof = clock_window_bound(arm, capacities, issue=tie_issue, horizon=clock_cutoff, model_horizon=horizon)
            derived[arm.name] = proof
            if proof["lower"] > proof["initial_lower"]:
                guards = [guard] if cutoff_guard is None else [guard, cutoff_guard]
                model.add(clock[tie_issue] >= proof["lower"]).only_enforce_if(guards)
    donor = min(arms, key=lambda a: max(a.hint)) if fixed is None else next(a for a in arms if a.name == fixed)
    if fixed is not None:
        model.add(active[fixed] == 1)
    for name, guard in active.items():
        model.add_hint(guard, int(name == donor.name))
    for key, tick in zip(donor.names, donor.hint, strict=True):
        model.add_hint(clock[key], tick)
    model.add_hint(finish, max(donor.hint) + 1)
    if tie_issue is None:
        model.minimize(finish)
    else:
        if not all(tie_issue in arm.names for arm in arms):
            raise ValueError("makespan tiebreak requires an issue shared by every arm")
        weight = horizon + 1
        model.minimize(weight * finish + clock[tie_issue])
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    first = None
    if metrics:

        class Incumbent(cp_model.CpSolverSolutionCallback):
            def __init__(self):
                super().__init__()
                self.first = None

            def on_solution_callback(self):
                if self.first is None:
                    self.first = {
                        "objective": self.objective_value,
                        "bound": self.best_objective_bound,
                        "deterministic_time": self.deterministic_time,
                    }

        recorder = Incumbent()
        status = solver.solve(model, recorder)
        first = recorder.first
    else:
        status = solver.solve(model)
    if status == cp_model.MODEL_INVALID:
        raise ValueError(solver.response_proto.solution_info)
    feasible = status in (cp_model.FEASIBLE, cp_model.OPTIMAL)
    selected = next((arm for arm in arms if feasible and solver.value(active[arm.name])), None)
    length = solver.value(finish) if feasible else None
    dates = None
    if selected is not None:
        dates = [solver.value(clock[key]) for key in selected.names]
        check(selected, dates, length, capacities, pinned)
    objective_bound = solver.best_objective_bound
    extra = {}
    if tie_issue is not None:
        # Every secondary clock lies in [0, horizon - 1].
        extra = {
            "tie_issue": tie_issue,
            "tie_tick": solver.value(clock[tie_issue]) if feasible else None,
            "weighted_objective_bound": objective_bound,
            "weighted_objective": solver.objective_value if feasible else None,
        }
        objective_bound = ceil((objective_bound - (horizon - 1)) / weight)
    if clock_cutoff is not None:
        extra["clock_window_proofs"] = derived
    if metrics:
        response = solver.response_proto
        extra["model_variables"] = len(model.proto.variables)
        extra["model_constraints"] = len(model.proto.constraints)
        extra["binary_propagations"] = response.num_binary_propagations
        extra["integer_propagations"] = response.num_integer_propagations
        extra["lp_iterations"] = response.num_lp_iterations
        extra["first_incumbent"] = first
    return {
        "status": solver.status_name(status),
        "bound": objective_bound,
        "cycles": length,
        "selected": selected.name if selected else None,
        "deterministic_time": solver.response_proto.deterministic_time,
        "branches": solver.num_branches,
        "conflicts": solver.num_conflicts,
        "static_bounds": floors,
        **extra,
    }, dates
