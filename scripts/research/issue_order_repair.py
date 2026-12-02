"""Build a temporary CP-SAT repair neighborhood from a feasible issue calendar.

Keep the order of successive issues on each chosen engine slot. Absolute issue
times and scratch lifetimes stay movable. The input model remains the authority
for evaluating a candidate or drawing a whole-graph optimality conclusion.
"""

import argparse
from collections import Counter
from heapq import heappop, heappush
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from scripts.research.temporal_domain_closure import difference_system, temporal_bounds

ISSUE_ENGINES = {"cumul_alu", "cumul_valu", "cumul_load", "cumul_store", "cumul_flow"}
INT64_MAX = 2**63 - 1


def _at(expr, values):
    return expr.offset + sum(c * values[v] for v, c in zip(expr.vars, expr.coeffs, strict=True))


def _precedence(model, before, after):
    # end(before) <= start(after), in ordinary CP-SAT linear-row form.
    coeffs = Counter()
    for sign, expr in ((1, after.start), (-1, before.end)):
        for v, c in zip(expr.vars, expr.coeffs, strict=True):
            coeffs[v] += sign * c
    row = model.constraints.add().linear
    for v, c in sorted(coeffs.items()):
        if c:
            row.vars.append(v)
            row.coeffs.append(c)
    row.domain.extend([before.end.offset - after.start.offset, INT64_MAX])


def _minimum_cut(model, hard, lo, hi, makespan, target, first_row):
    """Cut the fewest added order arcs across all longest temporal paths."""
    from ortools.graph.python import max_flow

    if target != lo[makespan] - 1:
        raise ValueError("minimum cut requires a target one below the ordered temporal floor")
    hints, initial, _, edges = hard
    source = len(lo)
    # All new rows together cost less than any mandatory arc.
    mandatory = len(model.constraints) - first_row + 1
    flow = max_flow.SimpleMaxFlow()
    for (i, j), slack in edges.items():
        lag = hints[j] - hints[i] - slack
        if lo[i] + lag > hi[j]:
            flow.add_arc_with_capacity(i, j, mandatory)
    for i, bound in enumerate(initial):
        if bound > hi[i]:
            flow.add_arc_with_capacity(source, i, mandatory)
    removable = []
    for r in range(first_row, len(model.constraints)):
        linear = model.constraints[r].linear
        endpoints = dict(zip(linear.coeffs, linear.vars, strict=True))
        if len(linear.vars) != 2 or set(endpoints) != {-1, 1}:
            raise ValueError("minimum cut requires order edges between single timestamp variables")
        i, j = endpoints[-1], endpoints[1]
        if lo[i] + linear.domain[0] > hi[j]:
            flow.add_arc_with_capacity(i, j, 1)
            removable.append((i, j, r))
    if flow.solve(source, makespan) != flow.OPTIMAL:
        raise RuntimeError("minimum cut solve failed")
    if flow.optimal_flow() == 0:
        raise ValueError("the extracted graph contains no critical path to makespan")
    if flow.optimal_flow() >= mandatory:
        raise ValueError("the temporal floor is reachable by a mandatory path")
    side = set(flow.get_source_side_min_cut())
    return [r for i, j, r in removable if i in side and j not in side]


def issue_order_neighborhood(model, *, keep_order=True, scratch_tracks=False, release_for=None, minimum_cut=False):
    """Freeze incumbent issue presence and construct temporary resource-order constraints."""
    values = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    for i, var in enumerate(model.variables):
        if i not in values and len(var.domain) == 2 and var.domain[0] == var.domain[1]:
            values[i] = var.domain[0]
    if len(values) != len(model.variables) or any(
        not any(a <= values[i] <= b for a, b in zip(v.domain[::2], v.domain[1::2], strict=True))
        for i, v in enumerate(model.variables)
    ):
        raise ValueError("a complete incumbent is required")
    source_rows = len(model.constraints)
    guards = set()
    engines = {}
    chains = []
    resources = ISSUE_ENGINES | ({"cumul_scratch"} if scratch_tracks else set())
    for index, row in enumerate(model.constraints):
        if row.name not in resources or row.WhichOneof("constraint") != "cumulative":
            continue
        resource = row.cumulative
        if row.enforcement_literal or resource.capacity.vars or resource.capacity.offset <= 0:
            raise ValueError(f"unsupported conditional or variable resource capacity in {row.name}")
        active = []
        for ref, demand in zip(resource.intervals, resource.demands, strict=True):
            entry = model.constraints[ref]
            interval = entry.interval
            if entry.WhichOneof("constraint") != "interval" or demand.vars or demand.offset <= 0:
                raise ValueError(f"expected a positive constant demand in {row.name}")
            if row.name != "cumul_scratch" and (interval.size.vars or interval.size.offset != 1 or demand.offset != 1):
                raise ValueError(f"expected one-cycle, unit-demand instructions in {row.name}")
            enabled = True
            for literal in entry.enforcement_literal:
                v = literal if literal >= 0 else -1 - literal
                guards.add(v)
                enabled &= values[v] == int(literal >= 0)
            if enabled:
                tick = _at(interval.start, values)
                end = _at(interval.end, values)
                if end <= tick or end != tick + _at(interval.size, values):
                    raise ValueError("incumbent interval has inconsistent endpoints")
                active.append((tick, ref, end, demand.offset))
        # Earliest available track first, with deterministic tie-breaking by
        # track index. Each track contributes just its consecutive precedences.
        tracks = [(float("-inf"), i, None) for i in range(resource.capacity.offset)]
        pairs = {}
        for tick, ref, end, demand in sorted(active):
            if demand > len(tracks):
                raise ValueError(f"incumbent demand exceeds {row.name} capacity")
            occupied = [heappop(tracks) for _ in range(demand)]
            for available, track, previous in occupied:
                if available > tick:
                    raise ValueError(f"incumbent exceeds {row.name} capacity at {tick}")
                if previous is not None:
                    pairs[previous, ref] = None
                heappush(tracks, (end, track, ref))
        chains.extend(pairs)
        engines[row.name] = {"row": index, "active": len(active), "precedences": len(pairs)}
    if scratch_tracks and "cumul_scratch" not in engines:
        raise ValueError("scratch tracks require a fixed-capacity aggregate cumul_scratch row")
    if not engines:
        raise ValueError("no scheduling-engine cumulatives found")
    for v in guards:
        model.variables[v].domain[:] = [values[v], values[v]]
    if minimum_cut and (release_for is None or not keep_order):
        raise ValueError("minimum cut requires a release horizon and ordered resources")
    hard = difference_system(model) if minimum_cut else None
    if keep_order:
        for resource in engines.values() if release_for is None else ():
            # Retain the index so that constraints referencing interval rows
            # keep exactly the same meaning.
            model.constraints[resource["row"]].ClearField("cumulative")
        for before, after in chains:
            _precedence(model, model.constraints[before].interval, model.constraints[after].interval)
    released = 0
    if release_for is not None:
        if not keep_order:
            raise ValueError("critical chain release requires an order")
        (makespan,) = (i for i, v in enumerate(model.variables) if v.name == "makespan")
        lo, hi, _ = temporal_bounds(model, (makespan, release_for))
        if hard is not None:
            removed_rows = _minimum_cut(model, hard, lo, hi, makespan, release_for, source_rows)
            for idx in removed_rows:
                model.constraints[idx].ClearField("linear")
            released = len(removed_rows)
        else:
            for idx, (before, after) in enumerate(chains, start=source_rows):
                end = model.constraints[before].interval.end
                start = model.constraints[after].interval.start
                earliest = end.offset + sum(
                    c * (lo[v] if c > 0 else hi[v]) for v, c in zip(end.vars, end.coeffs, strict=True)
                )
                latest = start.offset + sum(
                    c * (hi[v] if c > 0 else lo[v]) for v, c in zip(start.vars, start.coeffs, strict=True)
                )
                if earliest > latest:
                    model.constraints[idx].ClearField("linear")
                    released += 1
    return {"fixed_issue_mode_variables": len(guards), "ordered": keep_order, "released": released, "engines": engines}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--modes-only", action="store_true", help="keep the original capacities for a matched control")
    parser.add_argument(
        "--scratch-tracks",
        action="store_true",
        help="order each scratch word across variable lifetimes in a fixed-capacity aggregate cumul_scratch row",
    )
    parser.add_argument(
        "--release-for", type=int, help="release order edges on paths exceeding this horizon; keep original capacities"
    )
    parser.add_argument("--minimum-cut", action="store_true", help="release a minimum cut for a one-cycle target")
    args = parser.parse_args()
    m = cp_model_pb2.CpModelProto.FromString(args.model.read_bytes())
    print(
        json.dumps(
            issue_order_neighborhood(
                m,
                keep_order=not args.modes_only,
                scratch_tracks=args.scratch_tracks,
                release_for=args.release_for,
                minimum_cut=args.minimum_cut,
            )
        )
    )
    args.out.write_bytes(m.SerializeToString())


if __name__ == "__main__":
    main()
