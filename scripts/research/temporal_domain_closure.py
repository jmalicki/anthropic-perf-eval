"""Propagate entailed differences with a feasible hint as a shortest-path potential."""

import argparse
from heapq import heapify, heappop, heappush
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

MIN_I64, MAX_I64 = -(2**63), 2**63 - 1


def _distances(edges, distances):
    """Multi-source Dijkstra initialized by distances from an implicit source."""
    queue = [(d, i) for i, d in enumerate(distances)]
    heapify(queue)
    while queue:
        d, i = heappop(queue)
        if d != distances[i]:
            continue
        for j, cost in edges[i]:
            alt = d + cost
            if alt < distances[j]:
                distances[j] = alt
                heappush(queue, (alt, j))
    return distances


def difference_system(model):
    """Extract the active unary and difference constraints and their feasible potential."""
    domains = [list(v.domain) for v in model.variables]
    n = len(domains)
    lo = [d[0] for d in domains]
    hi = [d[-1] for d in domains]
    h = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    fixed = {i: a for i, (a, b) in enumerate(zip(lo, hi, strict=True)) if a == b}
    if any(i in h and h[i] != value for i, value in fixed.items()):
        raise ValueError("hint contradicts a singleton domain")
    h.update(fixed)
    if len(h) != n or any(
        not any(a <= h[i] <= b for a, b in zip(d[::2], d[1::2], strict=True)) for i, d in enumerate(domains)
    ):
        raise ValueError("expected an in-domain complete hint")
    edges = {}

    def add_edge(i, j, lag):
        slack = h[j] - h[i] - lag
        if slack < 0:
            raise ValueError("hint violates an active temporal difference")
        if (i, j) not in edges or slack < edges[i, j]:
            edges[i, j] = slack

    for row in model.constraints:
        if row.WhichOneof("constraint") != "linear":
            continue
        # A hint alone never activates a constraint.
        if any(fixed.get(v if v >= 0 else -1 - v) != int(v >= 0) for v in row.enforcement_literal):
            continue
        linear = row.linear
        offset = 0
        free = {}
        for i, c in zip(linear.vars, linear.coeffs, strict=True):
            if i < 0:
                raise ValueError("expected canonical nonnegative linear variable indices")
            if i in fixed:
                offset += c * fixed[i]
            else:
                free[i] = free.get(i, 0) + c
        terms = [(i, c) for i, c in free.items() if c]
        if not 1 <= len(terms) <= 2 or not linear.domain:
            continue
        lower = linear.domain[0] if linear.domain[0] != MIN_I64 else None
        upper = linear.domain[-1] if linear.domain[-1] != MAX_I64 else None
        i, c = terms[0]
        if len(terms) == 2 and terms[1][1] != -c:
            continue
        if c < 0:
            lower, upper = (-upper if upper is not None else None), (-lower if lower is not None else None)
            c, offset = -c, -offset
        if lower is not None:
            lower = -((offset - lower) // c)
        if upper is not None:
            upper = (upper - offset) // c
        if len(terms) == 1:
            if lower is not None:
                lo[i] = max(lo[i], lower)
            if upper is not None:
                hi[i] = min(hi[i], upper)
        else:
            j = terms[1][0]
            if lower is not None:
                add_edge(j, i, lower)
            if upper is not None:
                add_edge(i, j, -upper)

    if any(not a <= h[i] <= b for i, (a, b) in enumerate(zip(lo, hi, strict=True))):
        raise ValueError("hint violates an active unary bound")
    return h, lo, hi, edges


def temporal_bounds(model, target=None):
    """Propagate domain hulls with an optional upper bound used for diagnostics."""
    h, lo, hi, edges = difference_system(model)
    n = len(lo)
    forward, reverse = [[] for _ in range(n)], [[] for _ in range(n)]
    for (i, j), slack in edges.items():
        forward[i].append((j, slack))
        reverse[j].append((i, slack))
    earlier = _distances(forward, [h[i] - a for i, a in enumerate(lo)])
    upper_slack = [b - h[i] for i, b in enumerate(hi)]
    if target is not None:
        i, limit = target
        upper_slack[i] = min(upper_slack[i], limit - h[i])
    later = _distances(reverse, upper_slack)
    return [h[i] - earlier[i] for i in range(n)], [h[i] + later[i] for i in range(n)], len(edges)


def close_temporal_domains(model, *, makespan_limit=None):
    """Write back implied bounds for the full model or the requested target-horizon decision."""
    target = None
    if makespan_limit is not None:
        (index,) = (i for i, v in enumerate(model.variables) if v.name == "makespan")
        target = (index, makespan_limit)
    lower, upper, edge_count = temporal_bounds(model, target)
    changes = {}
    lower_changes = upper_changes = 0
    for i, var in enumerate(model.variables):
        domain = var.domain
        a, b = lower[i], upper[i]
        if a == domain[0] and b == domain[-1]:
            continue
        trimmed = []
        for left, right in zip(domain[::2], domain[1::2], strict=True):
            if max(a, left) <= min(b, right):
                trimmed.extend((max(a, left), min(b, right)))
        if not trimmed:
            raise ValueError(f"temporal bounds imply an empty domain at variable {i}")
        changes[i] = trimmed
        lower_changes += trimmed[0] > domain[0]
        upper_changes += trimmed[-1] < domain[-1]
    for i, trimmed in changes.items():
        model.variables[i].domain[:] = trimmed
    dropped = 0
    if target is not None:
        keep = []
        for i, value in zip(model.solution_hint.vars, model.solution_hint.values, strict=True):
            if i in changes and not any(
                a <= value <= b for a, b in zip(changes[i][::2], changes[i][1::2], strict=True)
            ):
                dropped += 1
            else:
                keep.append((i, value))
        model.ClearField("solution_hint")
        model.solution_hint.vars.extend(i for i, _ in keep)
        model.solution_hint.values.extend(value for _, value in keep)
    return {
        "edges": edge_count,
        "variables_tightened": len(changes),
        "lower_bounds": lower_changes,
        "upper_bounds": upper_changes,
        "hints_dropped": dropped,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--makespan-limit", type=int, help="run closure for a target horizon and discard incompatible hint entries"
    )
    args = parser.parse_args()
    model = cp_model_pb2.CpModelProto.FromString(args.model.read_bytes())
    print(json.dumps(close_temporal_domains(model, makespan_limit=args.makespan_limit)))
    args.out.write_bytes(model.SerializeToString())


if __name__ == "__main__":
    main()
