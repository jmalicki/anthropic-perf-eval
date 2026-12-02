"""Get candidate dual multipliers from a fractional boundary schedule."""

from collections import defaultdict

from .model import Window
from .verify import assess

SCALE = 1_000_000


def prices(window):
    from ortools.linear_solver import pywraplp

    g = window.graph
    lp = pywraplp.Solver.CreateSolver("GLOP")
    lp.SetNumThreads(1)
    vars_by_time = {}
    constraints = []
    usage = defaultdict(list)

    def row(tag, rhs, terms):
        c = lp.RowConstraint(-lp.infinity(), rhs, "")
        for var, coeff in terms:
            c.SetCoefficient(var, coeff)
        constraints.append((tag, c))

    for t in range(window.width):
        for n in window.active:
            if t < window.height[n]:
                continue
            v = vars_by_time[n, t] = lp.NumVar(0, 1, "")
            prev = vars_by_time.get((n, t - 1))
            for r, units in g.demand[n].items():
                usage[r, t].append((v, units))
                if prev is not None:
                    usage[r, t].append((prev, -units))
            if prev is not None:
                row(["monotone", n, t], 0, [(prev, 1), (v, -1)])
            for p, lag in window.parents[n].items():
                row(["edge", p, n, t], 0, [(v, 1), (vars_by_time[p, t - lag], -1)])
            if t == window.width - 1:
                lp.Objective().SetCoefficient(v, g.demand[n].get(window.resource, 0))
    for (r, t), terms in usage.items():
        row(["capacity", r, t], g.cap[r], terms)
    lp.Objective().SetMaximization()
    # Zero prices always certify an upper bound, even without an optimal LP.
    if lp.Solve() != pywraplp.Solver.OPTIMAL:
        return []
    result = []
    for tag, c in constraints:
        price = round(c.dual_value() * SCALE)
        if price > 0:
            result.append([*tag, price])
    return result


def prove(graph, resource, horizon, head, tail, witness=None):
    certificate = {
        "schema": "dag-window-certificate/1",
        "graph_sha256": graph.digest,
        "resource": resource,
        "horizon": horizon,
        "head": head,
        "tail": tail,
        "scale": SCALE,
        "prices": {},
        "witness": witness,
    }
    for side, width in (("head", head), ("tail", tail)):
        window = Window(graph, resource, side, width)
        certificate["prices"][side] = prices(window)
    certificate["result"] = assess(graph, certificate)
    return certificate
