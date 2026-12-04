"""Certify a radius-one native retiming obstruction and expose a global FLOW lag."""

import argparse
from collections import Counter, defaultdict, deque
from hashlib import sha256
import heapq
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from endpoint import objective_cap, read_model, require, tighten
from joint_flow import active, in_domain, replay
from joint_flow_order import tight_graph
from optimizer import MAX, linear
from prefix import CAPACITY, task_list
from scripts.research.cpsat_schedule_crossover import makespan_objective

HERE = Path(__file__).parent
SOURCE = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
DONOR = "176c2acc802369222a73c66c611b72a63f19e958bee7281c74bb723811093e47"
HORIZON = 882
REFERENCE_MODE_VARIANTS = tuple(
    f"shift_{i}"
    for i in (
        10,
        11,
        12,
        13,
        14,
        15,
        876,
        878,
        879,
        943,
        944,
        1038,
        11929,
        11930,
        11988,
        11990,
        11991,
        11992,
        11993,
        11994,
    )
)


def dependency_certificate(reasons, roots):
    pending = list(roots)
    proof = {}
    while pending:
        key = pending.pop()
        if key not in proof:
            why, premises = reasons[key]
            proof[key] = (why, premises)
            pending.extend(premises)
    return proof


def neighborhood_antecedents(source, donor, fixed, proof, engine, booked):
    issue_guards = defaultdict(list)
    for resource, clock, guard in task_list(source):
        if guard is None or active([guard], donor):
            issue_guards[resource, clock].append(guard)
    guards, lower, upper = set(), set(), set()

    def issue_assumptions(resource, clock, advanced):
        selected = issue_guards[resource, clock]
        require(len(selected) == 1, "capacity explanation requires one source issue per clock")
        if selected[0] is not None:
            guards.add(selected[0])
        # The threshold fixes one side of the date. Pinning the exact issue
        # tick for capacity requires the opposite side.
        (lower if advanced else upper).add(clock)

    for clock, advanced in booked:
        issue_assumptions(engine, clock, advanced)
    for (clock, advanced), (cause, premises) in proof.items():
        if cause[0] == "capacity":
            resource = cause[1]
            issue_assumptions(resource, clock, 1 - advanced)
            for previous, moved in premises:
                issue_assumptions(resource, previous, moved)
        elif cause[0] == "arc":
            row = source.constraints[cause[-1]]
            guards.update(row.enforcement_literal)
            if row.HasField("linear"):
                for i in row.linear.vars:
                    if i in fixed and list(source.variables[i].domain) == [0, 1]:
                        guards.add(i if donor[i] else ~i)
        else:
            require(cause[0] == "cap" or cause[:2] == ("anchor", "domain"), "unexpected proof leaf")
    fingerprint = sha256(json.dumps([sorted(guards), sorted(lower), sorted(upper)]).encode()).hexdigest()
    fixed_names = {source.variables[max(guard, ~guard)].name for guard in guards}
    return {
        "original_guards": len(guards),
        "issue_lower_bounds": len(lower),
        "issue_upper_bounds": len(upper),
        "distinct_issue_dates": len(lower | upper),
        "free_reference_mode_variants": sorted(set(REFERENCE_MODE_VARIANTS) - fixed_names),
        "sha256": fingerprint,
    }


def neighborhood(source, donor, goal):
    fixed, anchors, predecessors, by_engine, order = tight_graph(source, donor, include_order=False)
    require(not order, "unexpected lane order")
    issues = {index for clocks in by_engine.values() for index in clocks}
    require(not issues & fixed, "an issue clock would be fixed as a mode")
    require(
        all(max(g, ~g) in fixed for row in source.constraints for g in row.enforcement_literal),
        "an original guard could change within the neighborhood",
    )
    successors = defaultdict(list)
    for target, edges in predecessors.items():
        for origin, lag, kind, row in edges:
            successors[origin].append((target, lag, kind, row))

    reasons = {}
    queue = deque()

    def assign(clock, advanced, why, premises=()):
        key = (clock, advanced)
        if key not in reasons:
            require((clock, 1 - advanced) not in reasons, "opposite advance bits forced")
            reasons[key] = (why, tuple(premises))
            queue.append(key)

    for clock, evidence in anchors.items():
        assign(clock, 0, ("anchor", *evidence))
    for clock in sorted(fixed):
        assign(clock, 0, ("fixed", clock))
    for clock in sorted(issues):
        if not in_domain(donor[clock] - 1, source.variables[clock].domain):
            assign(clock, 0, ("date_domain", clock))
    assign(goal, 1, ("cap", HORIZON))

    bins = []
    for engine, clocks in by_engine.items():
        ticks = defaultdict(list)
        for clock in clocks:
            ticks[donor[clock]].append(clock)
        bins.extend((engine, tick, ticks[tick], ticks[tick + 1]) for tick in range(min(ticks) - 1, max(ticks) + 1))

    rounds = 0
    while queue:
        rounds += 1
        while queue:
            clock, advanced = queue.popleft()
            graph = predecessors if advanced else successors
            for other, lag, kind, row in graph.get(clock, ()):
                assign(other, advanced, ("arc", lag, kind, row), [(clock, advanced)])
        for engine, tick, original, incoming in bins:
            stayed = [(i, 0) for i in original if (i, 0) in reasons]
            moved = [(i, 1) for i in incoming if (i, 1) in reasons]
            booked = stayed + moved
            capacity = CAPACITY[engine]
            if len(booked) > capacity:
                proof = dependency_certificate(reasons, booked)
                return {
                    "rounds": rounds,
                    "active_issue_clocks": len(issues),
                    "fixed_modes": sum(list(v.domain) == [0, 1] for v in source.variables),
                    "engine": engine,
                    "tick": tick,
                    "capacity": capacity,
                    "stayed": [source.variables[i].name for i, _ in stayed],
                    "advanced": [source.variables[i].name for i, _ in moved],
                    "derivation_counts": dict(Counter(why[0] for why, _ in proof.values())),
                    "derivation_sha256": sha256(json.dumps(sorted(proof.items())).encode()).hexdigest(),
                    "sufficient_neighborhood_antecedents": neighborhood_antecedents(
                        source, donor, fixed, proof, engine, booked
                    ),
                }
            if len(booked) == capacity:
                for clock in original:
                    if (clock, 0) not in reasons:
                        assign(clock, 1, ("capacity", engine, tick), booked)
                for clock in incoming:
                    if (clock, 1) not in reasons:
                        assign(clock, 0, ("capacity", engine, tick), booked)
    raise ValueError("no contradiction by advance-bit propagation")


def unconditional_arcs(source, values):
    graph = defaultdict(list)
    for index, row in enumerate(source.constraints):
        if row.enforcement_literal or not row.HasField("linear"):
            continue
        terms = sorted(zip(row.linear.coeffs, row.linear.vars, strict=True))
        if [k for k, _ in terms] != [-1, 1]:
            continue
        (_, origin), (_, target) = terms
        low, high = row.linear.domain[0], row.linear.domain[-1]
        for a, b, lag in ((origin, target, low), (target, origin, -high)):
            if lag <= -(1 << 50):
                continue
            slack = values[b] - values[a] - lag
            require(slack >= 0, "infeasible reference potential")
            graph[a].append((b, slack, lag, index))
    return graph


def strongest_path(origin, target, graph):
    frontier = [(0, 0, origin)]
    distances = {origin: (0, 0)}
    predecessor = {}
    while frontier:
        slack, length, clock = heapq.heappop(frontier)
        if distances[clock] != (slack, length):
            continue
        if clock == target:
            break
        for other, edge_slack, lag, row in graph.get(clock, ()):
            cost = (slack + edge_slack, length + 1)
            if other not in distances or cost < distances[other]:
                distances[other] = cost
                predecessor[other] = (clock, other, lag, row)
                heapq.heappush(frontier, (*cost, other))
    require(target in predecessor, "no original unconditional path")
    path = []
    while target != origin:
        edge = predecessor[target]
        path.append(edge)
        target = edge[0]
    return path[::-1]


def flow_lag(source, donor, goal):
    index = {v.name: i for i, v in enumerate(source.variables)}
    producer = index["c11002"]
    flows = [index[name] for name in ("c11633", "c11638")]
    require(CAPACITY["cumul_flow"] == 1, "unexpected FLOW capacity")
    tasks = Counter(task_list(source))
    require(all(tasks["cumul_flow", clock, None] == 1 for clock in flows), "expected two mandatory unit FLOW issues")
    flow_resource = next(row.cumulative for row in source.constraints if row.name == "cumul_flow")
    intervals = [
        i
        for i in flow_resource.intervals
        if not source.constraints[i].enforcement_literal and source.constraints[i].interval.start.vars[0] in flows
    ]
    graph = unconditional_arcs(source, donor)
    paths = [strongest_path(a, b, graph) for f in flows for a, b in ((producer, f), (f, goal))]
    lags = [sum(edge[2] for edge in path) for path in paths]
    baseline = sum(edge[2] for edge in strongest_path(producer, goal, graph))
    span = min(lags[::2]) + 1 + min(lags[1::2])
    require(span > baseline, "FLOW no longer strengthens the unconditional raw linear graph")
    candidate = cp_model_pb2.CpModelProto()
    candidate.CopyFrom(source)
    linear(candidate, "mandatory_flow_fork_makespan_lag", [(goal, 1), (producer, -1)], span, MAX)
    require(not replay(candidate, donor)["violations"], "native incumbent fails augmented replay")
    proof = {
        "flow_interval_rows": intervals,
        "paths": paths,
        "path_lags": lags,
        "unconditional_raw_linear_lag": baseline,
        "resource_lag": span,
        "row_name": candidate.constraints[-1].name,
        "candidate_sha256": sha256(candidate.SerializeToString(deterministic=True)).hexdigest(),
    }
    return producer, candidate, proof


def hull_impact(source, candidate, producer):
    clocks = {clock for _, clock, _ in task_list(source)}
    objective_cap(source, HORIZON)
    objective_cap(candidate, HORIZON)
    old, new = (tighten(model)[2] for model in (source, candidate))
    n = len(source.variables)
    return {
        "issue_upper_bounds_tightened": sum(old[n + i] < new[n + i] for i in clocks),
        "issue_lower_bounds_tightened": sum(old[i] < new[i] for i in clocks),
        "producer_before": [old[producer], -old[n + producer]],
        "producer_after": [new[producer], -new[n + producer]],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=HERE / "native-control.pb.gz")
    parser.add_argument("--donor", type=Path, default=HERE.parent / "native-middle-shifts/donor-905.json.gz")
    parser.add_argument("--export", type=Path, help="write the original objective with the certified FLOW row")
    args = parser.parse_args()
    raw, donor_raw = read_model(args.source), read_model(args.donor)
    require(sha256(raw).hexdigest() == SOURCE and sha256(donor_raw).hexdigest() == DONOR, "wrong source or donor")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    donor = json.loads(donor_raw)
    goal = makespan_objective(source)
    require(donor[goal] == HORIZON + 1 and not replay(source, donor)["violations"], "invalid native donor")
    neighborhood_proof = neighborhood(source, donor, goal)
    producer, candidate, flow_proof = flow_lag(source, donor, goal)
    neighborhood_with_lag = neighborhood(candidate, donor, goal)
    candidate_bytes = candidate.SerializeToString(deterministic=True)
    hulls = hull_impact(source, candidate, producer)
    if args.export:
        with args.export.open("xb") as output:
            output.write(candidate_bytes)
    print(
        json.dumps(
            {
                "source_sha256": SOURCE,
                "donor_sha256": DONOR,
                "target": HORIZON,
                "neighborhood": neighborhood_proof,
                "neighborhood_with_flow_lag": neighborhood_with_lag,
                "unrestricted_flow_lag": flow_proof,
                "h882_signed_hulls": hulls,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
