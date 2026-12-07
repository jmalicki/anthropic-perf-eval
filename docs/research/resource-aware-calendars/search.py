"""Estimate calendars using work on each resource reachable through precedence."""

import argparse
from collections import Counter, defaultdict
from graphlib import TopologicalSorter
import gzip
import heapq
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab._model import load_model, validate_budget
from cpsat_lab.priority_hint import _in_domain, _place, _precedences, _resource_jobs

ENGINES = {"cumul_load", "cumul_store", "cumul_alu", "cumul_valu", "cumul_flow"}


def reachability_work(order, after, jobs, capacities):
    """Count each reachable issue once, weighted by its exact resource demand."""
    ordinal = {clock: i for i, clock in enumerate(order)}
    weighted = defaultdict(Counter)
    for clock in order:
        for engine, amount in jobs[clock].items():
            weighted[engine][amount] |= 1 << ordinal[clock]
    volumes = {}
    reachable = {}
    for clock in reversed(order):
        mask = 1 << ordinal[clock]
        for succ in after[clock]:
            mask |= reachable[succ]
        reachable[clock] = mask
        service = [
            sum((mask & bitset).bit_count() * amount for amount, bitset in weighted[engine].items())
            for engine in capacities
        ]
        volumes[clock] = max((n + c - 1) // c for n, c in zip(service, capacities.values(), strict=True))
    return volumes


def path_release(order, incoming, floor):
    result = {}
    for clock in order:
        result[clock] = max([floor[clock], *(result[i] + delay for i, delay in incoming[clock].items())])
    return result


def parallel(order, release, demand, capacity, before, after, priority, tie):
    """Assign each date's slots among issues ready at that date."""
    remaining = {i: len(before[i]) for i in order}
    dates = release.copy()
    waiting = [(dates[i], i) for i in order if not remaining[i]]
    heapq.heapify(waiting)
    ready = []
    tick = waiting[0][0]
    while waiting or ready:
        while waiting and waiting[0][0] <= tick:
            _, i = heapq.heappop(waiting)
            heapq.heappush(ready, (priority[i], tie[i], i))
        occupied = Counter()
        deferred = []
        while ready:
            key = heapq.heappop(ready)
            i = key[-1]
            if any(occupied[engine] + amount > capacity[engine] for engine, amount in demand[i].items()):
                deferred.append(key)
                continue
            occupied.update(demand[i])
            dates[i] = tick
            for succ, delay in after[i].items():
                dates[succ] = max(dates[succ], tick + delay)
                remaining[succ] -= 1
                if not remaining[succ]:
                    if dates[succ] <= tick:
                        heapq.heappush(ready, (priority[succ], tie[succ], succ))
                    else:
                        heapq.heappush(waiting, (dates[succ], succ))
        ready = deferred
        heapq.heapify(ready)
        tick = tick + 1 if ready or not waiting else max(tick + 1, waiting[0][0])
    return dates


def proposals(proto, jobs, capacities, before, after, hint):
    order = tuple(TopologicalSorter(before).static_order())
    reverse_order = order[::-1]
    head = path_release(order, before, {i: proto.variables[i].domain[0] for i in order})
    tail = path_release(reverse_order, after, dict.fromkeys(order, 0))
    incoming_work = reachability_work(reverse_order, before, jobs, capacities)
    outgoing_work = reachability_work(order, after, jobs, capacities)

    def justify(placer, dates, weighted):
        back_tie = {i: -n for i, n in (incoming_work if weighted else head).items()}
        forward_tie = {i: -n for i, n in (outgoing_work if weighted else tail).items()}
        for round_ in range(4):
            yield round_, dates
            reverse = placer(
                reverse_order, tail, jobs, capacities, after, before, {i: -t for i, t in dates.items()}, back_tie
            )
            dates = placer(
                order, head, jobs, capacities, before, after, {i: -t for i, t in reverse.items()}, forward_tie
            )

    for placer in (_place, parallel):
        for direction in ("forward", "backward"):
            for weight in (0, 1, 2, 4):
                backward = direction == "backward"
                remaining = head if backward else tail
                work = incoming_work if backward else outgoing_work
                start = tail if backward else head
                score = {i: -(2 * remaining[i] + weight * work[i]) for i in order}
                tie = {i: -start[i] for i in order}
                if backward:
                    initial = placer(reverse_order, tail, jobs, capacities, after, before, score, tie)
                    dates = placer(
                        order, head, jobs, capacities, before, after, {i: -t for i, t in initial.items()}, tie
                    )
                else:
                    dates = placer(order, head, jobs, capacities, before, after, score, tie)
                for round_, dates in justify(placer, dates, bool(weight)):
                    tag = f"{placer.__name__}:{direction}:{weight}:{round_}"
                    yield tag, dates, bool(weight)
    if not hint:
        return
    guide = path_release(order, before, {i: hint.get(i, head[i]) for i in order})
    for placer in (_place, parallel):
        for tail_weight in (0, 4, 8, 12):
            for resource_weight in (0, 1, 2, 4, 8):
                score = {i: 8 * guide[i] - tail_weight * tail[i] - resource_weight * outgoing_work[i] for i in order}
                dates = placer(order, head, jobs, capacities, before, after, score, {i: -tail[i] for i in order})
                for round_, dates in justify(placer, dates, bool(resource_weight)):
                    tag = f"{placer.__name__}:source-hint:{tail_weight}:{resource_weight}:{round_}"
                    yield tag, dates, bool(resource_weight)


def complete(proto, presence, dates, horizon, budget):
    end = proto.objective.vars[0]
    end_domain = proto.variables[end].domain
    if horizon < end_domain[0]:
        return {"status": "OUT_OF_DOMAIN", "deterministic_time": 0.0}, None
    checker = cp_model_pb2.CpModelProto()
    checker.CopyFrom(proto)
    checker.ClearField("objective")
    checker.ClearField("solution_hint")
    model = load_model(checker)
    for i, value in [*presence.items(), *dates.items()]:
        model.add(model.get_int_var_from_proto_index(i) == value)
    if horizon < end_domain[-1]:
        model.add(model.get_int_var_from_proto_index(end) <= horizon)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    report = {"status": solver.status_name(status), "deterministic_time": solver.response_proto.deterministic_time}
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        values = list(solver.response_proto.solution)
        report["objective"] = values[end]
        report["assignment_sha256"] = sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()
        return report, values
    if status == cp_model.MODEL_INVALID:
        raise ValueError(solver.response_proto.solution_info)
    return report, None


def rank(proto, jobs, capacities, before, after, hint, work_filter):
    ranked = []
    seen = set()
    for name, dates, weighted in proposals(proto, jobs, capacities, before, after, hint):
        if work_filter is not None and weighted != work_filter:
            continue
        key = tuple(sorted(dates.items()))
        if key in seen or any(not _in_domain(proto.variables[i].domain, tick) for i, tick in dates.items()):
            continue
        seen.add(key)
        ranked.append((max(dates.values()) + 1, name, dates))
    return sorted(ranked)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--incumbent", type=int, required=True)
    parser.add_argument("--complete", type=int, default=0, help="maximum number of strict candidates to complete")
    parser.add_argument("--completion-budget", type=float, default=0.1)
    parser.add_argument("--use-model-hint", action="store_true")
    ablation = parser.add_mutually_exclusive_group()
    ablation.add_argument(
        "--require-work", dest="work_filter", action="store_true", help="use only work-weighted policies"
    )
    ablation.add_argument("--omit-work", dest="work_filter", action="store_false", help="omit transitive resource work")
    parser.set_defaults(work_filter=None)
    parser.add_argument("--assignment", type=Path)
    arg = parser.parse_args()
    validate_budget(arg.completion_budget)
    if arg.complete < 0:
        parser.error("--complete must be nonnegative")
    raw = arg.source.read_bytes()
    source = gzip.decompress(raw) if raw.startswith(b"\x1f\x8b") else raw
    proto = cp_model_pb2.CpModelProto.FromString(source)
    load_model(proto)
    objective = proto.objective
    if (
        not proto.HasField("objective")
        or list(objective.coeffs) != [1]
        or objective.offset
        or objective.scaling_factor not in (0, 1)
        or objective.domain
    ):
        raise ValueError("expected an integer, unit-coefficient end-time minimization")
    guide = dict(zip(proto.solution_hint.vars, proto.solution_hint.values, strict=True))
    guide.update((i, v.domain[0]) for i, v in enumerate(proto.variables) if v.domain[0] == v.domain[-1])
    rows = [i for i, row in enumerate(proto.constraints) if row.name in ENGINES]
    if not rows:
        raise ValueError("source has no recognized engine cumulatives")
    jobs, capacities = _resource_jobs(proto, rows, guide)
    if not jobs or any(amount > capacities[e] for work in jobs.values() for e, amount in work.items()):
        raise ValueError("invalid engine calendar")
    before, after = _precedences(proto, jobs, guide)
    presence = {
        max(lit, ~lit): guide[max(lit, ~lit)]
        for rid in rows
        for member in proto.constraints[rid].cumulative.intervals
        for lit in proto.constraints[member].enforcement_literal
    }
    ranked = rank(proto, jobs, capacities, before, after, guide if arg.use_model_hint else {}, arg.work_filter)
    print(
        json.dumps(
            {
                "source_sha256": sha256(source).hexdigest(),
                "job_count": len(jobs),
                "proposals": len(ranked),
                "incumbent": arg.incumbent,
                "best": [(h, tag) for h, tag, _ in ranked[:8]],
            }
        ),
        flush=True,
    )
    for horizon, label, dates in [row for row in ranked if row[0] < arg.incumbent][: arg.complete]:
        result, assignment = complete(proto, presence, dates, horizon, arg.completion_budget)
        print(json.dumps({"policy": label, "proposed": horizon, **result}), flush=True)
        if assignment:
            if arg.assignment:
                with arg.assignment.open("x") as file:
                    json.dump(assignment, file, separators=(",", ":"))
            break


if __name__ == "__main__":
    main()
