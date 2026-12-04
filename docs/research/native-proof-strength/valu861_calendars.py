"""Test named clock and mode alternatives around the native VALU overload."""

from collections import defaultdict, deque
from hashlib import sha256
from itertools import combinations
import json

from ortools.sat import cp_model_pb2

from endpoint import close_bounds, read_model, require, signed_precedences
from joint_flow import active, replay
from one_tick_retiming import DONOR, HERE, SOURCE, flow_lag, makespan_objective
from prefix import CAPACITY, task_list

VALU = (11002, 11186, 11187, 11223, 11093, 11094, 11282)
ALTERNATIVES = (11093, 11094, 11282)


class InconsistentCalendar(ValueError):
    """A necessary source difference or capacity row is violated."""


def propagate_calendar(source, lower, incoming, issues):
    """Propagate active differences and reserve the singleton issue dates."""
    count = len(source.variables)
    outgoing = defaultdict(list)
    for target, rows in incoming.items():
        for origin, lag in rows:
            outgoing[origin].append((target, lag))
    by_clock = defaultdict(list)
    by_tick = defaultdict(list)
    for engine, clock in issues:
        by_clock[clock].append(engine)
        for tick in range(lower[clock], 1 - lower[count + clock]):
            by_tick[engine, tick].append(clock)

    pending, queued = deque(), set()
    occupied = defaultdict(set)

    def enqueue(index):
        if index not in queued:
            queued.add(index)
            pending.append(index)

    def update(index, bound, reason):
        if bound <= lower[index]:
            return
        opposite = (index + count) % (2 * count)
        clock = index % count
        if bound > -lower[opposite]:
            raise InconsistentCalendar(
                {
                    "clock": source.variables[clock].name,
                    "domain": [lower[clock], -lower[count + clock]],
                    "new_signed_lower": [index >= count, bound],
                    "reason": reason,
                }
            )
        lower[index] = bound
        enqueue(index)

    def update_issue(clock):
        for engine in by_clock[clock]:
            start, end = lower[clock], -lower[count + clock]
            capacity = CAPACITY[engine]

            def available(tick):
                booked = occupied[engine, tick]
                return len(booked) < capacity or clock in booked

            lo, hi = start, end
            while not available(lo) and lo < hi:
                lo += 1
            while not available(hi) and lo < hi:
                hi -= 1
            if lo == hi and not available(lo):
                raise InconsistentCalendar(
                    {
                        "overload": [engine, lo, capacity],
                        "booked": [source.variables[i].name for i in sorted(occupied[engine, lo] | {clock})],
                    }
                )
            update(clock, lo, ["saturated", engine, start])
            update(count + clock, -hi, ["saturated", engine, end])
            if lo == hi and clock not in occupied[engine, lo]:
                occupied[engine, lo].add(clock)
                if len(occupied[engine, lo]) == capacity:
                    for other in by_tick[engine, lo]:
                        if other not in occupied[engine, lo]:
                            enqueue(other)

    try:
        for clock in by_clock:
            update_issue(clock)
        while pending:
            index = pending.popleft()
            queued.remove(index)
            for target, lag in outgoing.get(index, ()):
                update(
                    target,
                    lower[index] + lag,
                    ["precedence", source.variables[index % count].name, index >= count, lag],
                )
            update_issue(index % count)
    except InconsistentCalendar as conflict:
        return {"resource_conflict": conflict.args[0]}
    return {"status": "open"}


def study(source, donor):
    goal, count = makespan_objective(source), len(source.variables)
    by_name = {variable.name: i for i, variable in enumerate(source.variables)}
    require(all(source.variables[i].name == f"c{i}" for i in VALU), "different source issue coordinates")
    _, with_flow_lag, _ = flow_lag(source, donor, goal)
    _, base, ordinary, guarded = signed_precedences(with_flow_lag)
    tasks = task_list(source)
    original_active = {clock for _, clock, guard in tasks if guard is None or active([guard], donor)}
    for clock in VALU:
        mode = ~by_name[f"shift_{clock}"] if clock in ALTERNATIVES else None
        require(tasks.count(("cumul_valu", clock, mode)) == 1, "unexpected source VALU variant")

    def probe(horizon, *, shift_on=(), shift_off=(), early=(), late=(), freeze=False, inspect_lanes=()):
        values = list(donor)
        for clock in shift_on:
            values[by_name[f"shift_{clock}"]] = 1
        for clock in shift_off:
            values[by_name[f"shift_{clock}"]] = 0
        lower = base.copy()
        lower[goal], lower[count + goal] = horizon, -horizon
        issues = [(e, clock) for e, clock, guard in tasks if guard is None or active([guard], values)]
        require(len(set(issues)) == len(issues), "duplicate source unit issue")
        for _, clock in issues:
            if clock in original_active:
                width = (0 if freeze else 1) + int(clock in early)
                lower[clock] = max(lower[clock], donor[clock] - width)
                lower[count + clock] = max(lower[count + clock], -(donor[clock] + int(clock in late)))
        for i, variable in enumerate(source.variables):
            if list(variable.domain) == [0, 1]:
                lower[i], lower[count + i] = values[i], -values[i]
        incoming = {
            i: set(ordinary.get(i, ())) | {edge for p, edges in cases.items() if active([p], values) for edge in edges}
            for i, cases in guarded.items()
        }
        incoming.update({i: edges for i, edges in ordinary.items() if i not in incoming})
        try:
            require(all(lower[i] <= -lower[count + i] for i in range(count)), "empty initial hull")
            close_bounds(lower, incoming, {})
        except ValueError as conflict:
            return {"difference_conflict": str(conflict)}
        dates = [[lower[i], -lower[count + i]] for i in inspect_lanes]
        result = propagate_calendar(source, lower, incoming, issues)
        if inspect_lanes:
            result["alternatives_before_capacity"] = dates
        return result

    fixed_883 = {}
    for clock in ALTERNATIVES:
        lanes = [by_name[f"alu_c{clock}_{j}"] for j in range(8)]
        fixed_883[clock] = probe(883, shift_on=(clock,), freeze=True, inspect_lanes=lanes)
    wider_882 = []
    for clock in VALU[1:]:
        for direction in ("early", "late"):
            wider_882.append({"clock": clock, "direction": direction, "result": probe(882, **{direction: (clock,)})})
    mode_882 = []
    for k in range(4):
        for selected in combinations(ALTERNATIVES, k):
            mode_882.append({"enabled": selected, "result": probe(882, shift_on=selected, late=VALU[1:])})
    return {"source_sha256": SOURCE, "fixed_883": fixed_883, "wider_882": wider_882, "mode_882": mode_882}


if __name__ == "__main__":
    raw = read_model(HERE / "native-control.pb.gz")
    raw_donor = read_model(HERE.parent / "native-middle-shifts/donor-905.json.gz")
    require(sha256(raw).hexdigest() == SOURCE and sha256(raw_donor).hexdigest() == DONOR, "source or donor mismatch")
    model = cp_model_pb2.CpModelProto.FromString(raw)
    assignment = json.loads(raw_donor)
    require(not replay(model, assignment)["violations"], "donor replay rejected")
    print(json.dumps(study(model, assignment), sort_keys=True))
