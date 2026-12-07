"""Derive scoped timing and capacity obstructions from source rows."""

from collections import Counter, defaultdict
import argparse
from heapq import heapify, heappop, heappush
import gzip
from itertools import combinations
import json
from pathlib import Path

from ortools.sat import cp_model_pb2 as pb

from repair import ENGINES, engine_jobs, literal, neighborhood, objective_clock

MIN_I64, MAX_I64 = -(1 << 63), (1 << 63) - 1


def source_edges(proto):
    """Keep unconditional differences and rows whose guards are fixed in the source slice."""
    zero = len(proto.variables)
    fixed = {i: v.domain[0] for i, v in enumerate(proto.variables) if len(v.domain) == 2 and v.domain[0] == v.domain[1]}
    edges: list[tuple[int, int, int, str | int]] = [
        (zero, i, v.domain[0], "domain") for i, v in enumerate(proto.variables)
    ]
    edges += [(i, zero, -v.domain[-1], "domain") for i, v in enumerate(proto.variables)]
    for index, row in enumerate(proto.constraints):
        if any(fixed.get(max(lit, ~lit)) != int(lit >= 0) for lit in row.enforcement_literal):
            continue
        if row.HasField("linear"):
            lin = row.linear
            if not lin.domain:
                continue
            terms = Counter()
            offset = 0
            for i, coeff in zip(lin.vars, lin.coeffs, strict=True):
                if i in fixed:
                    offset += fixed[i] * coeff
                else:
                    terms[i] += coeff
            variables = [(i, coeff) for i, coeff in terms.items() if coeff]
            if len(variables) == 1:
                ((v, coeff),) = variables
                u = zero
            elif len(variables) == 2 and variables[0][1] == -variables[1][1]:
                (v, coeff), (u, _) = variables
            else:
                continue
            if coeff < 0:
                u, v, coeff = v, u, -coeff
            if lin.domain[0] != MIN_I64:
                edges.append((u, v, -((offset - lin.domain[0]) // coeff), index))
            if lin.domain[-1] != MAX_I64:
                edges.append((v, u, -((lin.domain[-1] - offset) // coeff), index))
        elif row.HasField("lin_max"):
            maximum = row.lin_max
            if list(maximum.target.coeffs) == [1]:
                for expr in maximum.exprs:
                    if list(expr.coeffs) == [1]:
                        edges.append((expr.vars[0], maximum.target.vars[0], expr.offset - maximum.target.offset, index))
    return edges


def lane_edges(jobs, capacity, values):
    """Preserve an explicit lane assignment induced by the incumbent order."""
    groups = defaultdict(lambda: defaultdict(list))
    edges = []
    for i, amounts in jobs.items():
        for engine, amount in amounts.items():
            groups[engine][values[i]].extend([i] * amount)
    for engine, tick_jobs in groups.items():
        previous = [None] * capacity[engine]
        for _, jobs_at_tick in sorted(tick_jobs.items()):
            for lane, issue in enumerate(sorted(jobs_at_tick)):
                if previous[lane] is not None:
                    edges.append((previous[lane], issue, 1, engine))
                previous[lane] = issue
    return edges


def from_anchor(n, edges, potential, starts):
    graph = [[] for _ in range(n)]
    distance = [float("inf")] * n
    parent = [None] * n
    for a, b, lag, label in edges:
        slack = potential[b] - potential[a] - lag
        if slack < 0:
            raise ValueError(f"invalid incumbent potential for {(a, b, lag, label)}")
        graph[a].append((b, slack, lag, label))
    for node, weight in starts:
        distance[node] = weight
    queue = [(weight, node) for node, weight in starts]
    heapify(queue)
    while queue:
        current, a = heappop(queue)
        if current != distance[a]:
            continue
        for b, slack, lag, label in graph[a]:
            value = current + slack
            if value < distance[b]:
                distance[b] = value
                parent[b] = a, lag, label
                heappush(queue, (value, b))
    return distance, parent


def conditional_windows(edges, values, domain, provenance=None):
    n = len(values)
    # The verified incumbent remains a feasible potential for original rows.
    # Private neighborhood bounds seed shortest paths and may be tighter.
    lower_slack, lower_parent = from_anchor(n, edges, values, [(i, values[i] - d[0]) for i, d in enumerate(domain)])
    latest_slack, upper_parent = from_anchor(
        n,
        [(b, a, lag, label) for a, b, lag, label in edges],
        [-v for v in values],
        [(i, d[-1] - values[i]) for i, d in enumerate(domain)],
    )
    lo = [v - d for v, d in zip(values, lower_slack)]
    hi = [v + d for v, d in zip(values, latest_slack)]
    if provenance is None:
        return lo, hi
    closure = []
    for parents, reasons in zip((lower_parent, upper_parent), provenance, strict=True):
        seen = {}
        for i in range(n):
            chain = []
            u = i
            while u not in seen and parents[u] is not None:
                chain.append(u)
                u = parents[u][0]
            support = seen.get(u, reasons[u])
            seen[u] = support
            for node in chain:
                seen[node] = support
        closure.append([seen[i] for i in range(n)])
    return lo, hi, closure


def saturation(edges, values, domains, jobs, caps, proto, original_domains):
    """Propagate compulsory windows within a fixed radius and implementation slice."""
    groups = defaultdict(dict)
    for i, amount in jobs.items():
        for engine, size in amount.items():
            groups[engine][i] = size
    log = []
    provenance = [
        [
            frozenset({i}) if i in jobs and bounds[side] != original_domains[i][side] else frozenset()
            for i, bounds in enumerate(domains)
        ]
        for side in (0, -1)
    ]
    for _ in range(len(values)):
        lo, hi, (need_lo, need_hi) = conditional_windows(edges, values, domains, provenance)
        bad = [(i, lo[i], hi[i]) for i in range(len(lo)) if lo[i] > hi[i]]
        if bad:
            i = bad[0][0]
            return {"propagation": log, "date_contradictions": bad, "radius_support": sorted(need_lo[i] | need_hi[i])}
        updates = {}
        provenance = [need_lo.copy(), need_hi.copy()]
        for engine, amounts in groups.items():
            reason = proto.constraints[engine].name
            for begin in sorted({lo[i] for i in amounts}):
                deadlines = Counter()
                for i, amount in amounts.items():
                    if lo[i] >= begin:
                        deadlines[hi[i]] += amount
                used = 0
                for end in sorted(deadlines):
                    used += deadlines[end]
                    available = caps[engine] * (end - begin + 1)
                    if used < available:
                        continue
                    inside = [i for i in amounts if begin <= lo[i] and hi[i] <= end]
                    witness = {
                        "engine": reason,
                        "window": [begin, end],
                        "used": used,
                        "slots": available,
                        "clocks": inside,
                    }
                    support = frozenset().union(*(need_lo[i] | need_hi[i] for i in inside))
                    if used > available:
                        return {"propagation": log, "overload": witness, "radius_support": sorted(support)}
                    moved = []
                    for i in amounts:
                        low, high = updates.get(i, (lo[i], hi[i]))
                        if lo[i] < begin <= hi[i] <= end and high > begin - 1:
                            high = begin - 1
                            provenance[1][i] = need_hi[i] | support
                        elif begin <= lo[i] <= end < hi[i] and low < end + 1:
                            low = end + 1
                            provenance[0][i] = need_lo[i] | support
                        if (low, high) != updates.get(i, (lo[i], hi[i])):
                            updates[i] = low, high
                            moved.append((i, low, high))
                    if moved:
                        log.append(witness | {"updates": moved})
        if not updates:
            return {"propagation": log, "stable": True}
        domains = [(lo[i], hi[i]) if i not in updates else updates[i] for i in range(len(lo))]
    raise ValueError("saturation did not converge")


def most_loaded(jobs, caps, lo, hi, proto):
    groups = defaultdict(dict)
    for i, amount in jobs.items():
        for engine, size in amount.items():
            groups[engine][i] = size
    best = {}
    for engine, amounts in groups.items():
        witness = None
        for begin in set(lo[i] for i in amounts):
            deadlines = Counter()
            for i, size in amounts.items():
                if lo[i] >= begin:
                    deadlines[hi[i]] += size
            used = 0
            for end in sorted(deadlines):
                used += deadlines[end]
                available = caps[engine] * (end - begin + 1)
                key = (used - available, used, -begin, -end)
                if witness is None or key > witness[0]:
                    witness = key, begin, end, used, available
        if witness is None:
            continue
        _, begin, end, used, available = witness
        best[proto.constraints[engine].name] = {
            "window": [begin, end],
            "compulsory": used,
            "slots": available,
            "clocks": [i for i in amounts if lo[i] >= begin and hi[i] <= end],
        }
    return best


def analyze(proto, incumbent, radius, *, wider=None):
    goal = objective_clock(proto)
    n = len(incumbent) + 1
    values = [*incumbent, 0]
    jobs, caps = engine_jobs(proto, incumbent)
    # Select the incumbent mode for this certificate. No clock dates or
    # makespan cap from the empirical neighborhood enter these source edges.
    scoped = neighborhood(proto, incumbent, {}, goal, incumbent[goal], 0, True)
    scoped.variables[goal].domain[:] = proto.variables[goal].domain
    for row in scoped.constraints:
        if row.HasField("exactly_one") and not row.enforcement_literal:
            for lit in row.exactly_one.literals:
                index = max(lit, ~lit)
                scoped.variables[index].domain[:] = [incumbent[index]] * 2
    here_fixed = {i for i, v in enumerate(scoped.variables) if v.domain[0] == v.domain[-1]}
    for r in scoped.constraints:
        if r.name in ENGINES:
            for member in r.cumulative.intervals:
                guards = scoped.constraints[member].enforcement_literal
                if all(literal(incumbent, lit) for lit in guards) and any(
                    max(lit, ~lit) not in here_fixed for lit in guards
                ):
                    raise ValueError("presence is not guaranteed under fixed implementations")
    edges = source_edges(scoped)
    lanes = lane_edges(jobs, caps, incumbent)
    source_distances, _ = from_anchor(n, edges, values, [(n - 1, 0)])
    ablate = {}
    proof_path = []
    for e in [None, *caps]:
        chosen = [*edges, *(row for row in lanes if row[-1] != e)]
        distances, parents = from_anchor(n, chosen, values, [(n - 1, 0)])
        ablate["all_lane_orders" if e is None else proto.constraints[e].name] = values[goal] - distances[goal]
        if e is None:
            at = goal
            while at != n - 1:
                source, lag, kind = parents[at]
                proof_path.append((source, at, lag, kind))
                at = source
    minimal_orders = []
    for count in range(len(caps) + 1):
        for engines in combinations(caps, count):
            if any(set(previous).issubset(engines) for previous, _ in minimal_orders):
                continue
            chosen = [*edges, *(row for row in lanes if row[-1] in engines)]
            distances, _ = from_anchor(n, chosen, values, [(n - 1, 0)])
            if values[goal] - distances[goal] == incumbent[goal]:
                minimal_orders.append((engines, values[goal] - distances[goal]))
    private = neighborhood(proto, incumbent, jobs, goal, incumbent[goal] - 1, radius, True, wider=wider)
    domains = [*[v.domain for v in private.variables], [0, 0]]
    lo, hi = conditional_windows(edges, values, domains)
    infeasible_dates = [(i, lo[i], hi[i]) for i in range(n) if lo[i] > hi[i]]
    original = [*[v.domain for v in scoped.variables], [0, 0]]
    saturation_result = saturation(edges, values, domains, jobs, caps, proto, original)
    output = {
        "fixed_mode_difference_floor": values[goal] - source_distances[goal],
        "fixed_lane_order_bounds": ablate,
        "inclusion_minimal_lane_order_sets": [
            [proto.constraints[e].name for e in engines] for engines, _ in minimal_orders
        ],
        "binding_chain": list(reversed(proof_path)),
        "radius": radius,
        "radius_date_contradictions": infeasible_dates,
        "radius_windows": most_loaded(jobs, caps, lo, hi, proto) if not infeasible_dates else None,
        "saturation": saturation_result,
    }
    if saturation_result.get("radius_support") and wider is None:
        support = {i: jobs[i] for i in saturation_result["radius_support"]}
        replay = neighborhood(proto, incumbent, support, goal, incumbent[goal] - 1, radius, True)
        reproduced = saturation(
            edges, values, [*[v.domain for v in replay.variables], [0, 0]], jobs, caps, proto, original
        )
        if not ("overload" in reproduced or "date_contradictions" in reproduced):
            raise ValueError("the isolated radius support did not reproduce infeasibility")
        output["support_only"] = {k: v for k, v in reproduced.items() if k != "propagation"}
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("assignment", type=Path)
    parser.add_argument("--radius", type=int, default=1)
    args = parser.parse_args()
    if args.radius < 0:
        parser.error("--radius must be nonnegative")
    data = gzip.decompress(args.source.read_bytes())
    proto = pb.CpModelProto.FromString(data)
    incumbent = json.loads(gzip.decompress(args.assignment.read_bytes()))["positive_work"]
    print(json.dumps(analyze(proto, incumbent, args.radius), indent=2))


if __name__ == "__main__":
    main()
