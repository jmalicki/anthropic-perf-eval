"""Checked integer flows for weighted retiming cutoffs."""

from __future__ import annotations


class PriceFlow:
    """A reusable price network with optional terminal arcs to pin a cutoff."""

    def __init__(self, coefficients, edges, *, probe=()):
        from ortools.graph.python.max_flow import SimpleMaxFlow

        self.nodes = {key: i for i, key in enumerate(sorted(coefficients))}
        self.source, self.sink = len(self.nodes), len(self.nodes) + 1
        self.infinity = 1 + sum(abs(weight) for weight in coefficients.values())
        if self.infinity >= (1 << 63) or self.sink >= (1 << 31):
            raise ValueError("projected flow exceeds backend integer limits")
        self.flow = SimpleMaxFlow()
        self.flow.add_arc_with_capacity(self.source, self.sink, 0)
        self.pins = {}
        probe = set(probe)
        for key, node in self.nodes.items():
            weight = coefficients[key]
            programmable = key in probe
            if programmable or weight < 0:
                arc = self.flow.add_arc_with_capacity(self.source, node, max(0, -weight))
                if programmable:
                    self.pins[key, True] = arc
            if programmable or weight > 0:
                arc = self.flow.add_arc_with_capacity(node, self.sink, max(0, weight))
                if programmable:
                    self.pins[key, False] = arc
        self.implications = 0
        for a, b in edges:
            self.flow.add_arc_with_capacity(self.nodes[a], self.nodes[b], self.infinity)
            self.implications += 1

    def checked_solution(self):
        """Verify an integer feasible flow and the source cut of equal capacity."""
        flow = self.flow
        side = set(flow.get_source_side_min_cut())
        balance = [0] * (self.sink + 1)
        cut = 0
        for arc in range(flow.num_arcs()):
            tail, head, amount, capacity = flow.tail(arc), flow.head(arc), flow.flow(arc), flow.capacity(arc)
            if not 0 <= amount <= capacity:
                raise RuntimeError("invalid flow witness capacity")
            balance[tail] -= amount
            balance[head] += amount
            if tail in side and head not in side:
                cut += capacity
        value = flow.optimal_flow()
        if (
            self.source not in side
            or self.sink in side
            or any(balance[: self.source])
            or balance[self.source :] != [-value, value]
            or cut != value
        ):
            raise RuntimeError("flow witness and cut did not certify the same value")
        return value, {key for key, node in self.nodes.items() if node in side}

    def solve(self):
        status = self.flow.solve(self.source, self.sink)
        if status != self.flow.OPTIMAL:
            raise RuntimeError(f"max-flow failed with {status}")

    def contradicts(self, cutoff, value, limit):
        """Return an exact certified flow if pinning this truth value violates the price."""
        arc = self.pins[cutoff, value]
        old = self.flow.capacity(arc)
        # Whether the cut respects this pin or pays infinity, every schedule
        # satisfying the pin still has a cut of its original priced cost.
        self.flow.set_arc_capacity(arc, self.infinity)
        try:
            self.solve()
            if self.flow.optimal_flow() > limit:
                return self.checked_solution()[0]
            return None
        finally:
            self.flow.set_arc_capacity(arc, old)
