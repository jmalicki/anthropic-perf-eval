"""Derive resource-window floors for the complete fixed binding of each alternative."""

from collections import defaultdict
from hashlib import sha256
import json

from cpsat_lab.issue_bounds import _overload, issue_windows


def certify(graph, capacities, instruction_sha, *, include_windows=False):
    """Bind a necessary floor to every issue, lag and resource of one paid graph."""
    from scripts.kernel_lift import condense

    components = condense(graph)
    order = [i for component in components.order for i in components.members[component]]
    index = {i: position for position, i in enumerate(order)}
    if len(order) != graph.n or len(index) != graph.n:
        raise ValueError("expected a complete topological order")
    resources = [graph.ops[i].engine for i in order]
    if any(resource not in capacities for resource in resources):
        raise ValueError("unpriced resource in source")
    predecessors = [{} for _ in range(graph.n)]
    edges = []
    for (a, b), lag in sorted(graph.edges.items()):
        if index[a] >= index[b] or lag < 0:
            raise ValueError("the complete fixed endpoint fixture must be acyclic")
        if graph.ops[b].cycle < graph.ops[a].cycle + lag:
            raise ValueError("source witness violates its own lag")
        predecessors[index[b]][index[a]] = lag
        edges.append((a, b, lag))
    release, tails, complete = issue_windows(predecessors, resources, capacities)
    horizon = max(op.cycle for op in graph.ops) + 1
    if any(
        not low <= graph.ops[i].cycle <= horizon - high - 1 for i, low, high in zip(order, release, tails, strict=True)
    ):
        raise ValueError("source witness outside the derived endpoint windows")
    paired = max(range(graph.n), key=lambda i: release[i] + tails[i])
    floor = max(complete, release[paired] + tails[paired] + 1)
    ports = defaultdict(list)
    for i, name in enumerate(resources):
        ports[name].append(i)
    path_floor = floor
    overloads = []
    while floor < horizon:
        for name, members in ports.items():
            jobs = [(release[i], floor - 1 - tails[i], i) for i in members]
            overload = _overload(jobs, capacities[name])
            if overload is None:
                continue
            start, end, consumed = overload
            checked = [i for first, last, i in jobs if start <= first <= last <= end]
            slots = (end - start + 1) * capacities[name]
            if sorted(checked) != sorted(consumed) or len(checked) <= slots:
                raise ValueError("resource window does not support the proposed floor")
            overloads.append(
                {
                    "horizon": floor,
                    "resource": name,
                    "interval": [start, end],
                    "available_slots": slots,
                    "job_count": len(checked),
                    "jobs_sha256": sha256(json.dumps([order[i] for i in checked]).encode()).hexdigest(),
                }
            )
            floor += 1
            break
        else:
            break
    if floor > horizon:
        raise ValueError("derived floor exceeds the witnessed horizon")
    data = json.dumps([order, resources, edges, capacities], separators=(",", ":"), sort_keys=True)
    windows = json.dumps(list(zip(order, release, tails, strict=True)), separators=(",", ":"))
    report = {
        "instruction_sha256": instruction_sha,
        "fixed_graph_sha256": sha256(data.encode()).hexdigest(),
        "endpoint_windows_sha256": sha256(windows.encode()).hexdigest(),
        "source_issues": graph.n,
        "source_edges": len(edges),
        "retained_edges": len(edges),
        "horizon": horizon,
        "complete_resource_floor": complete,
        "joined_endpoint": {"op": order[paired], "release": release[paired], "trailing": tails[paired]},
        "path_floor": path_floor,
        "resource_overloads": overloads,
        "floor": floor,
    }
    if include_windows:
        return report, dict(zip(order, zip(release, tails, strict=True), strict=True))
    return report
