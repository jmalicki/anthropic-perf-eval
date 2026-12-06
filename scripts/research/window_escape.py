"""Verify a cross-engine window bound on an audited mandatory retiming graph."""

from scripts.kernel_lift import CAP, asap, condense, heights


def _incoming_lags(groups, root):
    distances = {root: 0}
    for current in reversed(groups.order):
        if current not in distances:
            continue
        for parent, lag in groups.preds[current]:
            distances[parent] = max(distances.get(parent, -1), distances[current] + lag)
    return distances


def _operations(graph, values):
    if any(type(i) is not int or not 0 <= i < graph.n for i in values) or len(set(values)) != len(values):
        raise ValueError("expected distinct operation IDs in graph order")
    return values


def verify_window_escape(graph, proof):
    """Prove that a left escape from a resource window overloads another port's prefix."""
    horizon = proof["horizon"]
    primary, first, last = proof["tight_window"]
    secondary, prefix_last = proof["prefix"]
    if any(type(i) is not int for i in (horizon, first, last, prefix_last)):
        raise ValueError("horizon and window endpoints must be integers")
    if primary not in CAP or secondary not in CAP or not 0 <= prefix_last < first <= last < horizon:
        raise ValueError("invalid issue engine or window endpoints")
    groups = condense(graph)
    early = asap(graph, groups)
    late = [horizon - tail for tail in heights(graph, groups)]
    inside = sum(op.engine == primary and first <= early[i] <= late[i] <= last for i, op in enumerate(graph.ops))
    capacity = CAP[primary] * (last - first + 1)
    escapes = _operations(graph, proof["escape_issues"])
    if not 0 <= capacity - inside < len(escapes):
        raise ValueError("no issue is compelled to escape the main window")
    for op in escapes:
        if not (graph.ops[op].engine == primary and early[op] < first <= late[op] <= last):
            raise ValueError(f"escape issue {op} cannot be used to charge the prefix")
    required_lag = first - 1 - prefix_last
    paths = [_incoming_lags(groups, groups.group[escape]) for escape in escapes]
    charged = _operations(graph, proof["common_predecessors"])
    if len(charged) <= CAP[secondary] * (prefix_last + 1):
        raise ValueError("prefix does not exceed capacity")
    for op in charged:
        if graph.ops[op].engine != secondary or any(path.get(groups.group[op], -1) < required_lag for path in paths):
            raise ValueError(f"issue {op} is not required in the prefix by every escape")
    return {
        "proved_bound": horizon + 1,
        "tight_window_issues": inside,
        "tight_window_capacity": capacity,
        "prefix_issues": len(charged),
        "prefix_capacity": CAP[secondary] * (prefix_last + 1),
        "common_lags": [[path[groups.group[op]] for path in paths] for op in charged],
    }
