"""Check a sparse dual from the input DAG directly, using only integer arithmetic."""

from collections import defaultdict

from .model import Window, integer, keys


def window_upper(window, scale, prices):
    graph = window.graph
    residual = defaultdict(int)
    active = set(window.active)
    last = window.width - 1
    for n in active:
        residual[n, last] = scale * graph.demand[n].get(window.resource, 0)
    constant = 0
    resource_price = defaultdict(dict)
    for *tag, numerator in prices:
        y = integer(numerator)
        kind, *args = tag
        t = integer(args[-1])
        if t >= window.width:
            raise ValueError("price outside its window")
        if kind == "capacity":
            r, _ = args
            constant += y * graph.cap[r]
            resource_price[r][t] = resource_price[r].get(t, 0) + y
        elif kind == "monotone":
            n, _ = args
            if n not in active or t <= window.height[n]:
                raise ValueError("invalid monotonicity price")
            residual[n, t] += y
            residual[n, t - 1] -= y
        elif kind == "edge":
            p, n, _ = args
            if n not in active or t < window.height[n] or p not in window.parents[n]:
                raise ValueError("price on absent edge or variable")
            lag = window.parents[n][p]
            residual[n, t] -= y
            residual[p, t - lag] += y
        else:
            raise ValueError(f"unknown dual row {kind}")
    # For y[n,t], a capacity price is paid on issue at t, and rebated on
    # issue at t+1 because a capacity row prices the cumulative difference.
    for n in active:
        for r, units in graph.demand[n].items():
            for t, y in resource_price[r].items():
                if t >= window.height[n]:
                    residual[n, t] -= units * y
                if t - 1 >= window.height[n]:
                    residual[n, t - 1] += units * y
    numerator = constant + sum(max(0, coeff) for coeff in residual.values())
    return min(numerator // scale, window.width * graph.cap[window.resource])


def assess(graph, cert):
    if cert["schema"] != "dag-window-certificate/1" or cert["graph_sha256"] != graph.digest:
        raise ValueError("certificate schema or graph digest mismatch")
    resource = cert["resource"]
    cap = graph.cap[resource]
    horizon = integer(cert["horizon"])
    scale = integer(cert["scale"], 1)
    keys(cert["prices"], ("head", "tail"))
    bounds = {}
    for side in ("head", "tail"):
        window = Window(graph, resource, side, cert[side])
        bounds[side] = window_upper(window, scale, cert["prices"][side])
    length = cert["head"] + cert["tail"]
    work = sum(d.get(resource, 0) for d in graph.demand.values())
    count_floor = (work + cap - 1) // cap
    # The combined floor is conditional on T >= length. Retain the count
    # bound alone when this query's edge windows overlap.
    disjoint = horizon >= length
    floor = count_floor
    if disjoint:
        middle = work - bounds["head"] - bounds["tail"]
        floor = max(floor, length + (middle + cap - 1) // cap)
    # If the conditional floor exceeds the total window length, a shorter
    # schedule would also contradict it after padding to exactly that length.
    global_floor = floor if disjoint and floor > length else count_floor
    witness = cert["witness"]
    upper = None if witness is None else graph.witness_length(witness)
    status = "INFEASIBLE" if floor > horizon else "UNKNOWN"
    if upper is not None and upper <= horizon:
        if status == "INFEASIBLE":
            raise ValueError("inconsistent witness and lower bound")
        status = "FEASIBLE"
    return {
        "status": status,
        "scope": graph.scope,
        "resource": resource,
        "horizon": horizon,
        "windows_disjoint": disjoint,
        "work": work,
        "capacity": cap,
        "window_upper": bounds,
        "count_floor": count_floor,
        "lower_bound": global_floor,
        "excess_work_at_horizon": (work - sum(bounds.values()) - cap * (horizon - length) if disjoint else None),
        "floor_for_disjoint_horizons": floor if disjoint else None,
        "witness_makespan": upper,
    }


def verify(graph, cert, *, horizon=None):
    keys(
        cert, ("schema", "graph_sha256", "resource", "horizon", "head", "tail", "scale", "prices", "witness", "result")
    )
    result = assess(graph, cert)
    if result != cert["result"]:
        raise ValueError("reported result differs from integer verification")
    if horizon is not None and integer(horizon) != cert["horizon"]:
        return assess(graph, {**cert, "horizon": horizon})
    return result
