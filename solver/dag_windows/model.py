"""A finite DAG of mandatory, unit-issue nodes with fixed resource demands."""

from collections import Counter
from graphlib import TopologicalSorter
from hashlib import sha256
import json


def integer(value, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(f"expected integer >= {minimum}, got {value!r}")
    return value


def keys(value, required):
    if not isinstance(value, dict) or set(value) != set(required):
        raise ValueError(f"expected fields {sorted(required)}")


def label(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected a nonempty name")
    return value


class Graph:
    def __init__(self, data):
        keys(data, ("schema", "scope", "capacities", "nodes", "edges"))
        if data["schema"] != "mandatory-unit-dag/1":
            raise ValueError("unsupported graph schema")
        self.scope = label(data["scope"])
        self.cap = {label(r): integer(c, 1) for r, c in data["capacities"].items()}
        self.demand = {label(n): {label(r): integer(v) for r, v in demands.items()}
                       for n, demands in data["nodes"].items()}
        if any(r not in self.cap for demands in self.demand.values() for r in demands):
            raise ValueError("unknown resource in node demand")
        self.pred = {n: {} for n in self.demand}
        self.succ = {n: {} for n in self.demand}
        for p, n, lag in data["edges"]:
            if p not in self.demand or n not in self.demand or p in self.pred[n]:
                raise ValueError("unknown endpoint or duplicate edge")
            self.succ[p][n] = self.pred[n][p] = integer(lag)
        self.order = list(TopologicalSorter(self.pred).static_order())
        encoded = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        self.digest = sha256(encoded).hexdigest()

    def witness_length(self, starts):
        keys(starts, self.demand)
        loads = Counter()
        for n in self.order:
            t = integer(starts[n])
            if any(t < starts[p] + lag for p, lag in self.pred[n].items()):
                raise ValueError(f"witness violates precedence into {n}")
            for r, units in self.demand[n].items():
                loads[t, r] += units
                if loads[t, r] > self.cap[r]:
                    raise ValueError(f"witness overloads {r} at {t}")
        return 1 + max(starts.values(), default=-1)


class Window:
    def __init__(self, graph, resource, side, width):
        if resource not in graph.cap or side not in ("head", "tail"):
            raise ValueError("invalid window resource or direction")
        self.graph = graph
        self.resource = resource
        self.width = integer(width)
        self.parents = graph.pred if side == "head" else graph.succ
        order = graph.order if side == "head" else graph.order[::-1]
        self.height = {}
        for n in order:
            self.height[n] = max((self.height[p] + lag for p, lag in self.parents[n].items()), default=0)
        needed = {n for n in order if self.height[n] < width and graph.demand[n].get(resource, 0)}
        for n in reversed(order):
            if n in needed:
                needed.update(self.parents[n])
        self.active = [n for n in order if n in needed]
