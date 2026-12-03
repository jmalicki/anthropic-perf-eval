"""Derive redundant packing bounds on shared CP-SAT precedence clocks."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from graphlib import CycleError, TopologicalSorter
import gzip
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from ortools.sat import cp_model_pb2

from scripts.research.cpsat_proto_ops import to_solver_model


INT_MAX = (1 << 63) - 1
INT_MIN = -(1 << 63)


def clock(expr):
    if list(expr.coeffs) == [1] and len(expr.vars) == 1 and expr.vars[0] >= 0:
        return expr.vars[0], expr.offset
    return None


def difference(row):
    if row.enforcement_literal or not row.HasField("linear"):
        return None
    data = row.linear
    if len(data.vars) != 2 or len(data.domain) != 2:
        return None
    target, source = data.vars
    if min(source, target) < 0 or source == target:
        return None
    if list(data.coeffs) == [-1, 1]:
        source, target = target, source
    elif list(data.coeffs) != [1, -1]:
        return None
    low, high = data.domain
    if high == INT_MAX and low != INT_MIN:
        return source, target, low
    if low == INT_MIN and INT_MIN < high < INT_MAX:
        return target, source, -high
    return None


class ClockGraph:
    def __init__(self, model):
        self.incoming = defaultdict(dict)
        self.outgoing = defaultdict(dict)
        self.frontiers = {}
        for row in model.constraints:
            if (edge := difference(row)) is not None:
                self.edge(*edge)
            if row.enforcement_literal or not row.HasField("lin_max"):
                continue
            top = clock(row.lin_max.target)
            if top is None:
                continue
            target, offset = top
            sources = [clock(term) for term in row.lin_max.exprs]
            for source in sources:
                if source is not None and source[0] != target:
                    self.edge(source[0], target, source[1] - offset)
            if row.name == "frontier_max" and not offset and all(source and not source[1] for source in sources):
                self.frontiers[target] = tuple(dict.fromkeys(source[0] for source in sources if source is not None))
        try:
            self.forward = tuple(TopologicalSorter(self.incoming).static_order())
        except CycleError:
            self.forward = None

    def edge(self, source, target, lag):
        if self.outgoing[source].get(target, INT_MIN) < lag:
            self.outgoing[source][target] = lag
            self.incoming[target][source] = lag

    def distances(self, anchor, reverse):
        adjacent = self.incoming if reverse else self.outgoing
        reached = {anchor: 0}
        if self.forward is None:
            # Every retained distance still comes from an explicit path.
            for _ in range(3):
                for x, distance in tuple(reached.items()):
                    for y, lag in adjacent[x].items():
                        reached[y] = max(reached.get(y, INT_MIN), distance + lag)
        else:
            order = reversed(self.forward) if reverse else self.forward
            for x in order:
                if x in reached:
                    for y, lag in adjacent[x].items():
                        reached[y] = max(reached.get(y, INT_MIN), reached[x] + lag)
        return reached

    def candidates(self, events, reverse, limit):
        adjacent = self.incoming if reverse else self.outgoing
        rank = Counter()
        for event in events:
            near = set(adjacent[event])
            near.update(b for n in tuple(near) for b in adjacent[n])
            rank.update(near)
        return [
            anchor
            for anchor, overlap in sorted(rank.items(), key=lambda item: (-item[1], item[0]))[:limit]
            if overlap > 1
        ]


@dataclass(frozen=True)
class Event:
    resource: int
    clock: int
    offset: int
    demand: int


def mandatory_events(model):
    by_clock = defaultdict(list)
    for row_index, row in enumerate(model.constraints):
        if row.enforcement_literal or not row.HasField("cumulative"):
            continue
        cumulative = row.cumulative
        cap = cumulative.capacity
        if cap.vars or cap.coeffs or cap.offset <= 0:
            continue
        seen = set()
        for interval_index, demand in zip(cumulative.intervals, cumulative.demands, strict=True):
            if interval_index in seen:
                continue
            seen.add(interval_index)
            interval = model.constraints[interval_index]
            if not interval.HasField("interval") or interval.enforcement_literal or demand.vars or demand.coeffs:
                continue
            atom = interval.interval
            start, end = clock(atom.start), clock(atom.end)
            if start is None or end != (start[0], start[1] + 1):
                continue
            if atom.size.vars or atom.size.coeffs or atom.size.offset != 1 or not 0 < demand.offset <= cap.offset:
                continue
            by_clock[start[0]].append(Event(row_index, start[0], start[1], demand.offset))
    return by_clock


@dataclass(frozen=True)
class Packing:
    lag: int
    resource: int
    release: int
    deadline: int
    work: int
    capacity: int


def packing(model, events):
    """Each selected event fits between left+release and right+deadline, inclusive."""
    rows = defaultdict(list)
    for event, release, deadline in events:
        rows[event.resource].append((deadline, release, event.demand))
    best = None
    for resource, terms in rows.items():
        capacity = model.constraints[resource].cumulative.capacity.offset
        releases = Counter()
        sorted_terms = sorted(terms)
        for index, (deadline, release, demand) in enumerate(sorted_terms):
            releases[release] += demand
            if index + 1 < len(sorted_terms) and sorted_terms[index + 1][0] == deadline:
                continue
            total = 0
            for start, demand in sorted(releases.items(), reverse=True):
                total += demand
                lag = start - deadline + (total + capacity - 1) // capacity - 1
                if best is None or lag > best.lag:
                    best = Packing(lag, resource, start, deadline, total, capacity)
    return best


def derive_bounds(model: cp_model_pb2.CpModelProto, *, anchors: int = 6, transitive: bool = False):
    """Return rows implied by unconditional precedences and mandatory unit events."""
    if anchors < 0:
        raise ValueError("anchor count must be nonnegative")
    graph = ClockGraph(model)
    events = mandatory_events(model)
    bounds = []
    for frontier, sources in graph.frontiers.items():
        below = graph.distances(frontier, reverse=True)
        above = graph.distances(frontier, reverse=False)
        for prefix in (True, False):
            clocks = sources if prefix else tuple(graph.outgoing[frontier])
            paths = below if prefix else above
            selected_clocks = [var for var in paths if var != frontier] if transitive else clocks
            selected = [event for var in selected_clocks for event in events[var]]
            source_tails = below if transitive else dict.fromkeys(sources, 0)
            fixed = packing(
                model,
                (
                    (
                        event,
                        (model.variables[event.clock].domain[0] if prefix else above[event.clock]) + event.offset,
                        (-source_tails[event.clock] if prefix else model.variables[event.clock].domain[-1])
                        + event.offset,
                    )
                    for event in selected
                ),
            )
            domain = model.variables[frontier].domain
            if fixed is not None and fixed.lag > (domain[0] if prefix else -domain[-1]):
                bounds.append((None if prefix else frontier, frontier if prefix else None, fixed))
            neighbors = graph.candidates([var for var in selected_clocks if events[var]], reverse=prefix, limit=anchors)
            for anchor in neighbors:
                if anchor == frontier:
                    continue
                path = graph.distances(anchor, reverse=not prefix)
                proof = packing(
                    model,
                    (
                        (
                            e,
                            (path[e.clock] if prefix else above[e.clock]) + e.offset,
                            (-source_tails[e.clock] if prefix else -path[e.clock]) + e.offset,
                        )
                        for e in selected
                        if e.clock in path
                    ),
                )
                direct = (below if prefix else above).get(anchor, INT_MIN)
                prior = max(
                    direct,
                    domain[0] - model.variables[anchor].domain[-1]
                    if prefix
                    else model.variables[anchor].domain[0] - domain[-1],
                )
                if proof is not None and proof.lag > prior:
                    bounds.append((anchor if prefix else frontier, frontier if prefix else anchor, proof))
    return bounds


def add_bounds(model: cp_model_pb2.CpModelProto, *, anchors: int = 6, transitive: bool = False):
    bounds = derive_bounds(model, anchors=anchors, transitive=transitive)
    bounds = [item for item in bounds if INT_MIN < item[2].lag < INT_MAX]
    for before, after, proof in bounds:
        row = model.constraints.add(name="frontier_resource_bound").linear
        if after is not None:
            row.vars.append(after)
            row.coeffs.append(1)
        if before is not None:
            row.vars.append(before)
            row.coeffs.append(-1)
        row.domain.extend((proof.lag, INT_MAX))
    return bounds


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path, help="exact factored model containing frontier_max rows")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--anchors", type=int, default=6, help="candidate relative endpoints per side and frontier")
    parser.add_argument(
        "--transitive", action="store_true", help="also count events joined to the frontier by hard paths"
    )
    args = parser.parse_args()
    if args.anchors < 0:
        parser.error("anchor count must be nonnegative")
    if args.out.exists():
        parser.error("output already exists")
    data = args.model.read_bytes()
    if args.model.suffix == ".gz":
        data = gzip.decompress(data)
    model = cp_model_pb2.CpModelProto.FromString(data)
    bounds = add_bounds(model, anchors=args.anchors, transitive=args.transitive)
    if error := to_solver_model(model).validate():
        parser.error(f"rewritten model is invalid: {error}")
    output = model.SerializeToString(deterministic=True)
    with NamedTemporaryFile(dir=args.out.parent) as temporary:
        temporary.write(gzip.compress(output, mtime=0) if args.out.suffix == ".gz" else output)
        temporary.flush()
        os.link(temporary.name, args.out)
    print(
        json.dumps(
            {
                "input_sha256": hashlib.sha256(data).hexdigest(),
                "output_sha256": hashlib.sha256(output).hexdigest(),
                "added": [{"before": before, "after": after, **asdict(proof)} for before, after, proof in bounds],
            }
        )
    )


if __name__ == "__main__":
    main()
