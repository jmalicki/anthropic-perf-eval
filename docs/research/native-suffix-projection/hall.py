"""Separate unit-demand issue windows using one integral capacitated flow."""

from dataclasses import dataclass
from itertools import count

from ortools.graph.python import max_flow


@dataclass(frozen=True)
class Cohort:
    demand: int
    windows: tuple[tuple[str, int, int], ...]


def cover(cohorts, calendars):
    """Route work to eligible (engine, date) slots and expose an exact Hall cut.

    Each window is half-open. Alternative windows and all units in a cohort
    are independently splittable. The caller proves that native work can
    always be routed in this relaxation.
    """
    cohorts = tuple(cohorts)
    if (
        not calendars
        or any(not slots or any(type(v) is not int or v < 0 for v in slots) for slots in calendars.values())
        or any(type(row.demand) is not int or row.demand <= 0 for row in cohorts)
    ):
        raise ValueError("expected positive integral demands and nonempty integral calendars")
    edges = [], [], []
    vertices = count(2)
    source, sink = 0, 1
    work = sum(row.demand for row in cohorts)
    trees = {}

    def add(before, after, limit):
        edges[0].append(before)
        edges[1].append(after)
        edges[2].append(limit)

    def engine_tree(slots):
        size = 1 << (len(slots) - 1).bit_length()
        nodes = [None] + [next(vertices) for _ in range(2 * size - 1)]
        for parent in range(1, size):
            add(nodes[parent], nodes[2 * parent], work + 1)
            add(nodes[parent], nodes[2 * parent + 1], work + 1)
        for tick, capacity in enumerate(slots):
            add(nodes[tick + size], sink, capacity)
        return nodes, size

    def add_window(vertex, engine, start, stop):
        if engine not in trees or not 0 <= start < stop <= len(calendars[engine]):
            raise ValueError("unsupported issue window")
        nodes, size = trees[engine]
        start += size
        stop += size
        while start < stop:
            if start % 2:
                add(vertex, nodes[start], work + 1)
                start += 1
            if stop % 2:
                stop -= 1
                add(vertex, nodes[stop], work + 1)
            start //= 2
            stop //= 2

    for engine, slots in calendars.items():
        trees[engine] = engine_tree(slots)
    job_nodes = [next(vertices) for _ in cohorts]
    for vertex, cohort in zip(job_nodes, cohorts, strict=True):
        add(source, vertex, cohort.demand)
        for engine, first, last in cohort.windows:
            add_window(vertex, engine, first, last)
    solver = max_flow.SimpleMaxFlow()
    solver.add_arcs_with_capacity(*edges)
    if solver.solve(source, sink) != solver.OPTIMAL:
        raise ValueError("max flow did not return OPTIMAL")
    flow = solver.optimal_flow()
    report = {"demand": work, "routed": flow, "cut": None}
    if flow == work:
        return report

    side = set(solver.get_source_side_min_cut())
    jobs = [i for i, vertex in enumerate(job_nodes) if vertex in side]
    windows = {}
    capacity = 0
    for engine, slots in calendars.items():
        difference = [0] * (len(slots) + 1)
        for i in jobs:
            for e, first, last in cohorts[i].windows:
                if e == engine:
                    difference[first] += 1
                    difference[last] -= 1
        windows[engine] = []
        live = 0
        for tick, slot_capacity in enumerate(slots):
            live += difference[tick]
            if live:
                capacity += slot_capacity
                if not windows[engine] or windows[engine][-1][1] != tick:
                    windows[engine].append([tick, tick + 1])
                else:
                    windows[engine][-1][1] = tick + 1
    required = sum(cohorts[i].demand for i in jobs)
    if required - capacity != work - flow:
        raise ValueError("Hall cut does not reproduce exact flow deficit")
    report["cut"] = {"cohorts": jobs, "windows": windows, "capacity": capacity, "demand": required}
    return report


def certify_windows(cohorts, calendars, windows):
    """Count all work confined to given slot sets without a solver."""
    if windows.keys() != calendars.keys():
        raise ValueError("missing engine in Hall certificate")
    cohorts = tuple(cohorts)
    if any(
        row.demand <= 0
        or any(
            engine not in calendars or not 0 <= begin < end <= len(calendars[engine])
            for engine, begin, end in row.windows
        )
        for row in cohorts
    ):
        raise ValueError("invalid support in Hall certificate")
    allowed = {}
    for engine, slots in calendars.items():
        flags = [False] * len(slots)
        for begin, end in windows[engine]:
            if not 0 <= begin < end <= len(slots) or any(flags[begin:end]):
                raise ValueError("invalid or overlapping Hall certificate window")
            flags[begin:end] = [True] * (end - begin)
        allowed[engine] = flags
    prefix = {}
    for engine, flags in allowed.items():
        missing = [0]
        for value in flags:
            missing.append(missing[-1] + int(not value))
        prefix[engine] = missing
    included = [
        i
        for i, row in enumerate(cohorts)
        if all(prefix[engine][end] == prefix[engine][begin] for engine, begin, end in row.windows)
    ]
    required = sum(cohorts[i].demand for i in included)
    capacity = sum(
        value
        for engine, slots in calendars.items()
        for value, present in zip(slots, allowed[engine], strict=True)
        if present
    )
    return {"cohorts": len(included), "demand": required, "capacity": capacity, "deficit": required - capacity}
