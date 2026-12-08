"""Choose and schedule instruction graphs with a shared set of compulsory issues."""

from collections import defaultdict
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class IssueGraph:
    """Each unit issue has engine demands. Each edge enforces t[b] >= t[a] + lag."""

    demands: tuple[tuple[tuple[str, int], ...], ...]
    edges: tuple[tuple[int, int, int], ...]
    latest: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True)
class ScheduleHint:
    """Issue coordinates from a feasible solve of one arm and the shared graph."""

    implementation: str
    cycles: int
    shared_ticks: tuple[int, ...]
    implementation_ticks: tuple[int, ...]

    @classmethod
    def from_result(cls, result):
        if result["implementation"] is None:
            raise ValueError("a schedule hint requires a feasible solver result")
        return cls(
            result["implementation"],
            result["cycles"],
            tuple(result["shared_ticks"]),
            tuple(result["implementation_ticks"]),
        )

    def validate(self, implementations, common, capacities, horizon):
        if (
            self.implementation not in implementations
            or type(self.cycles) is not int
            or not 1 <= self.cycles <= horizon
        ):
            raise ValueError("schedule hint requires an admitted implementation and finish tick")
        usage = defaultdict(int)
        for graph, ticks in (
            (common, self.shared_ticks),
            (implementations[self.implementation], self.implementation_ticks),
        ):
            if len(ticks) != len(graph.demands) or any(type(t) is not int or not 0 <= t < self.cycles for t in ticks):
                raise ValueError("schedule hint has invalid issue coordinates")
            if any(ticks[b] < ticks[a] + lag for a, b, lag in graph.edges):
                raise ValueError("schedule hint violates an issue dependency")
            if any(ticks[i] > latest for i, latest in graph.latest):
                raise ValueError("schedule hint violates an absolute deadline")
            for t, demands in zip(ticks, graph.demands, strict=True):
                for engine, units in demands:
                    usage[t, engine] += units
                    if usage[t, engine] > capacities[engine]:
                        raise ValueError("schedule hint violates engine capacity")


class PositiveCycle(ValueError):
    """The selected graph contains a cycle whose total minimum lag is positive."""


def distance_labels(graph):
    """Issue releases from zero and distances to the exclusive finish tick."""
    n = len(graph.demands)

    def longest(edges, initial):
        labels = [initial] * n
        for _ in range(n + 1):
            changed = False
            for a, b, lag in edges:
                if labels[b] < labels[a] + lag:
                    labels[b] = labels[a] + lag
                    changed = True
            if not changed:
                return labels
        raise PositiveCycle("positive cycle in instruction constraints")

    return longest(graph.edges, 0), longest([(b, a, lag) for a, b, lag in graph.edges], 1)


def window_floor(graphs, capacities):
    """Count issues on each resource inside each dependency-derived time window."""
    engines = defaultdict(list)
    floor = 0
    for graph in graphs:
        heads, tails = distance_labels(graph)
        for head, tail, demand in zip(heads, tails, graph.demands, strict=True):
            floor = max(floor, head + tail)
            for engine, units in demand:
                engines[engine].append((head, tail, units))
    for engine, jobs in engines.items():
        capacity = capacities[engine]
        # Insert cohorts at decreasing release dates; their tail histogram
        # counts all units trapped between head and finish-tail, inclusive.
        by_head = defaultdict(list)
        for head, tail, units in jobs:
            by_head[head].append((tail, units))
        histogram = defaultdict(int)
        for head in sorted(by_head, reverse=True):
            for tail, units in by_head[head]:
                histogram[tail] += units
            count = 0
            for tail in sorted(histogram, reverse=True):
                count += histogram[tail]
                floor = max(floor, head + tail + (count - 1) // capacity)
    return floor


def choose_schedule(
    choices,
    common,
    capacities,
    *,
    horizon,
    budget,
    expose_windows=True,
    resource_groups=False,
    prefer_floor=False,
    trace=False,
    start_hint: ScheduleHint | None = None,
):
    """Minimize the finish of one selected graph and independent compulsory work.

    The caller supplies a feasible horizon (or explicit target) in ticks.
    A choice can be selected as a whole. Shared issues use the same clock in
    every implementation. A feasible forced or open solve can supply a
    complete hint. Every alternative and issue clock remains free.
    """
    from ortools.sat.python import cp_model

    if (
        not choices
        or any(not isinstance(name, str) for name in choices)
        or type(horizon) is not int
        or horizon < 1
        or not isfinite(budget)
        or budget <= 0
    ):
        raise ValueError("expected implementations, a positive horizon and a positive deterministic budget")
    if any(type(n) is not int or n < 1 for n in capacities.values()):
        raise ValueError("capacities must be positive integers")
    model = cp_model.CpModel()
    selected = {name: model.new_bool_var(name) for name in choices}
    model.add_exactly_one(selected.values())
    finish = model.new_int_var(1, horizon, "finish")
    sources = {}

    def add_graph(graph, guard, name):
        times = []
        resources = sources[name] = defaultdict(list)
        for demands in graph.demands:
            t = model.new_int_var(0, horizon - 1, "")
            times.append(t)
            if guard is None:
                model.add(t < finish)
                interval = model.new_fixed_size_interval_var(t, 1, "")
            else:
                model.add(t < finish).only_enforce_if(guard)
                interval = model.new_optional_fixed_size_interval_var(t, 1, guard, "")
            for engine, count in demands:
                if engine not in capacities or type(count) is not int or count < 1:
                    raise ValueError("invalid engine demand")
                resources[engine].append((interval, count))
        for a, b, lag in graph.edges:
            if not (0 <= a < len(times) and 0 <= b < len(times)):
                raise ValueError("invalid precedence endpoints")
            row = model.add(times[b] >= times[a] + lag)
            if guard is not None:
                row.only_enforce_if(guard)
        for i, latest in graph.latest:
            if not 0 <= i < len(times) or type(latest) is not int:
                raise ValueError("invalid issue deadline")
            if latest < horizon - 1:
                row = model.add(times[i] <= latest)
                if guard is not None:
                    row.only_enforce_if(guard)
        return times

    shared = add_graph(common, None, None)
    arms = {name: add_graph(graph, selected[name], name) for name, graph in choices.items()}
    # Each hardware engine only sees competing work from one implementation
    # at a time. Equivalent separate capacity rows expose that partition.
    for group in [[name] for name in choices] if resource_groups else [list(choices)]:
        for engine, capacity in capacities.items():
            jobs = [job for name in [None, *group] for job in sources[name][engine]]
            if jobs:
                intervals, demands = zip(*jobs, strict=True)
                model.add_cumulative(intervals, demands, capacity)
    floors = {}
    for name, graph in choices.items():
        try:
            floors[name] = window_floor((graph, common), capacities)
        except PositiveCycle:
            # This arm cannot fit any finite horizon. Other arms still compete.
            floors[name] = horizon + 1
    if start_hint is not None:
        start_hint.validate(choices, common, capacities, horizon)
        model.add_hint(finish, start_hint.cycles)
        for t, tick in zip(shared, start_hint.shared_ticks, strict=True):
            model.add_hint(t, tick)
        for name, clock in arms.items():
            active = name == start_hint.implementation
            model.add_hint(selected[name], int(active))
            # The inactive intervals and all their precedence rows are guarded.
            ticks = start_hint.implementation_ticks if active else (0,) * len(clock)
            for t, tick in zip(clock, ticks, strict=True):
                model.add_hint(t, tick)
    elif prefer_floor:
        preferred = min(floors, key=floors.__getitem__)
        for name, guard in selected.items():
            model.add_hint(guard, int(name == preferred))
    if expose_windows:
        model.add(finish >= sum(floors[name] * var for name, var in selected.items()))
    model.minimize(finish)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    last_reported_bound = None

    def on_bound(value):
        nonlocal last_reported_bound
        last_reported_bound = value

    solver.best_bound_callback = on_bound
    events = []

    class Incumbents(cp_model.CpSolverSolutionCallback):
        def on_solution_callback(self):
            events.append(
                {
                    "cycles": self.value(finish),
                    "bound": self.best_objective_bound,
                    "branches": self.num_branches,
                }
            )

    status = solver.solve(model, Incumbents() if trace else None)
    if status == cp_model.MODEL_INVALID:
        raise ValueError(solver.solution_info())
    feasible = status in (cp_model.FEASIBLE, cp_model.OPTIMAL)
    winner = next((name for name, v in selected.items() if feasible and solver.value(v)), None)
    return {
        "status": solver.status_name(status),
        "implementation": winner,
        "cycles": solver.value(finish) if feasible else None,
        "bound": solver.best_objective_bound if feasible else last_reported_bound,
        **({"reported_incumbents": events} if trace else {}),
        "window_bounds": floors,
        "deterministic": solver.response_proto.deterministic_time,
        "branches": solver.num_branches,
        "shared_ticks": [solver.value(t) for t in shared] if feasible else [],
        "implementation_ticks": [solver.value(t) for t in arms[winner]] if feasible else [],
    }
