"""Verify integer retiming obstructions from saturated issue windows."""

from dataclasses import dataclass

from scripts.research.retiming_price_certificate import Certificate, Graph, collapse, integer


@dataclass(frozen=True)
class Window:
    resource: str
    start: int
    stop: int


def verify_saturation(graph: Graph, horizon: int, outer: tuple[int, int], rounds: list[list[Window]], overload: Window):
    """Replay exact saturated-window domain restrictions and verify the overload."""
    integer(horizon, "horizon", 1)
    for cap in outer:
        integer(cap, "outer movement")
    scope = Certificate(horizon, *outer, (), project_valu_shift=graph.project_valu_shift)
    groups, low, high, demand = collapse(graph, scope)

    def propagate():
        for i in groups.order:
            for parent, lag in groups.preds[i]:
                low[i] = max(low[i], low[parent] + lag)
        for i in reversed(groups.order):
            for child, lag in groups.succs[i]:
                high[i] = min(high[i], high[child] - lag)
        if any(a > b for a, b in zip(low, high, strict=True)):
            raise ValueError("certificate reaches an empty domain before its stated overload")

    def count(window: Window) -> tuple[int, int]:
        begin = integer(window.start, "interval start")
        end = integer(window.stop, "interval stop")
        if end <= begin or end > horizon or window.resource not in graph.capacities:
            raise ValueError("invalid resource interval in saturation certificate")
        work = sum(row[window.resource] for a, b, row in zip(low, high, demand, strict=True) if a >= begin and b < end)
        return work, graph.capacities[window.resource] * (end - begin)

    applied = 0
    propagate()
    for phase in rounds:
        for window in phase:
            work, capacity = count(window)
            if work != capacity:
                raise ValueError(f"window {window} is not saturated ({work} mandatory, {capacity} capacity)")
            for i, row in enumerate(demand):
                if not row[window.resource]:
                    continue
                # Other jobs must stay outside a saturated window. If only
                # one side is still possible, discard the other side's ticks.
                if low[i] < window.start <= high[i] < window.stop:
                    high[i] = window.start - 1
                elif window.start <= low[i] < window.stop <= high[i]:
                    low[i] = window.stop
            applied += 1
        propagate()
    work, capacity = count(overload)
    if work <= capacity:
        raise ValueError(f"final window has {work} compulsory issues and {capacity} capacity")
    return {
        "status": "INFEASIBLE",
        "stop": "saturation proof",
        "deterministic_time": 0.0,
        "saturated_windows": applied,
        "resource": overload.resource,
        "window": [overload.start, overload.stop],
        "mandatory_work": work,
        "capacity": capacity,
        "deficit": work - capacity,
    }
