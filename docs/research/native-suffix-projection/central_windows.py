"""Separate source-derived central resource windows on the joined native endpoints."""

import gzip
import json
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from ortools.sat import cp_model_pb2

from join_startup import ARCHIVE, SOURCE, checked_report, load_startup, setup
from hall import Cohort, certify_windows, cover
from choice_lags import add_choice_lags
from drain import complement_rules
from endpoint import close_bounds, objective_cap, read_model, require, signed_precedences
from prefix import CAPACITY, task_list
from joint_flow import hint_values, replay as verify_native

HORIZON = 882
FIRST, LAST = 7, 872


def active(guard, modes):
    if guard is None:
        return True
    value = modes.get(max(guard, ~guard))
    return None if value is None else value == int(guard >= 0)


def original_coordinates():
    startup = load_startup()
    head, hv, *_ = startup
    model, data, _, pins, usage, digest, shared = setup(startup)
    values = json.loads(gzip.decompress(ARCHIVE.read_bytes()))["assignment"]
    checked_report(model, data, values, pins, usage, digest, shared)
    tail = data[0]
    modes, dates = {}, {}
    startup_only = None
    for symbols, assignment in ((head, hv), (tail, values)):
        for i, symbol in symbols["guards"].items():
            value = assignment[symbol.index]
            require(i not in modes or modes[i] == value, "shared mode mismatch")
            modes[i] = value
        for (job, t), symbol in symbols["issues"].items():
            if assignment[symbol.index]:
                require(job not in dates, "one original interval issues twice")
                dates[job] = t
        if symbols is head:
            startup_only = modes.copy(), dates.copy()
    return modes, dates, digest, startup_only


def source_hull(source, tasks, modes, dates, closed_endpoints):
    goal = objective_cap(source, HORIZON)
    n = len(source.variables)
    add_choice_lags(source, {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]})
    _, bounds, ordinary, guarded = signed_precedences(source)
    bounds[goal] = HORIZON
    for i, value in modes.items():
        require(bounds[i] <= value <= -bounds[n + i], "tested mode lies outside the source")
        bounds[i], bounds[n + i] = value, -value
    free = (FIRST, LAST - 1) if closed_endpoints else (0, HORIZON - 1)
    for job, (_, clock, guard) in enumerate(tasks):
        if active(guard, modes) is True:
            low, high = (dates[job], dates[job]) if job in dates else free
            bounds[clock] = max(bounds[clock], low)
            bounds[n + clock] = max(bounds[n + clock], -high)
        elif job in dates:
            raise ValueError("pinned issue is not a known active source interval")
    for target, choices in guarded.items():
        for guard, edges in choices.items():
            if active(guard, modes) is True:
                ordinary[target].update(edges)
    require(all(bounds[i] <= -bounds[n + i] for i in range(n)), "known issue dates conflict")
    complements = complement_rules(guarded)
    return close_bounds(bounds, ordinary, complements), ordinary, guarded, complements


def pinned_slots(tasks, dates):
    occupied = Counter((tasks[i][0], tick) for i, tick in dates.items())
    require(all(count <= CAPACITY[engine] for (engine, _), count in occupied.items()), "overfull pinned slots")
    return {(engine, tick) for (engine, tick), count in occupied.items() if count == CAPACITY[engine]}


def eligible_span(job, task, bounds, guarded, dates, closed_endpoints, full_slots, horizon=HORIZON):
    engine, clock, guard = task
    n = len(bounds) // 2
    free = (FIRST, LAST) if closed_endpoints else (0, horizon)
    low, high = (dates[job], dates[job] + 1) if job in dates else free
    lower = max((bounds[p] + d for p, d in guarded.get(clock, {}).get(guard, ())), default=bounds[clock])
    upper = max((bounds[p] + d for p, d in guarded.get(n + clock, {}).get(guard, ())), default=bounds[n + clock])
    low = max(low, bounds[clock], lower)
    high = min(high, 1 - bounds[n + clock], 1 - upper)
    if job not in dates:
        while low < high and (engine, low) in full_slots:
            low += 1
        while low < high and (engine, high - 1) in full_slots:
            high -= 1
    return low, high


def close_pinned_slots(tasks, bounds, ordinary, guarded, complements, modes, dates, closed_endpoints):
    """Pass fully occupied issue dates back into the original clock lags."""
    full_slots = pinned_slots(tasks, dates)
    clocks = defaultdict(list)
    n = len(bounds) // 2
    for i, (_, clock, guard) in enumerate(tasks):
        if active(guard, modes) is not False:
            clocks[clock].append(i)
    strengthened = set()
    for _ in range(HORIZON):
        changed = False
        for clock, alternatives in clocks.items():
            known = [i for i in alternatives if active(tasks[i][2], modes) is True]
            guards = {tasks[i][2] for i in alternatives}
            if not known and not any(~g in guards for g in guards):
                continue
            ranges = [
                eligible_span(i, tasks[i], bounds, guarded, dates, closed_endpoints, full_slots)
                for i in (known or alternatives)
            ]
            choices = [(a, b) for a, b in ranges if a < b]
            require(choices and (not known or len(choices) == len(ranges)), f"no issue date for clock {clock}")
            low = max(bounds[clock], min(a for a, _ in choices))
            high = min(-bounds[n + clock], max(b - 1 for _, b in choices))
            require(low <= high, f"empty issue-clock hull at {clock}")
            if (low, high) != (bounds[clock], -bounds[n + clock]):
                changed = True
                strengthened.add(clock)
                bounds[clock], bounds[n + clock] = low, -high
        if not changed:
            break
        bounds = close_bounds(bounds, ordinary, complements)
    return bounds, len(strengthened)


def routed(tasks, bounds, guarded, modes, dates, closed_endpoints, service_window=None, horizon=HORIZON):
    bands = {}
    unsettled = defaultdict(lambda: defaultdict(list))
    work = defaultdict(int)
    known = Counter()
    possible_vectors = 0

    def credit(demand, windows):
        key = tuple(sorted(set(windows)))
        work[key] += demand

    full_slots = pinned_slots(tasks, dates)
    for i, (engine, clock, guard) in enumerate(tasks):
        chosen = active(guard, modes)
        if chosen is False:
            continue
        low, high = eligible_span(i, tasks[i], bounds, guarded, dates, closed_endpoints, full_slots, horizon)
        bands[i] = ((engine, low, high),) if low < high else ()
        if chosen is True:
            known[engine] += 1
            credit(8 if engine == "cumul_valu" else 1, bands[i])
        elif engine in ("cumul_alu", "cumul_valu"):
            unsettled[max(guard, ~guard)][engine].append((guard, i))
    for bit, pool in unsettled.items():
        vector = pool["cumul_valu"]
        scalar = pool["cumul_alu"]
        if not vector or not scalar:
            if service_window is not None:
                for _, i in vector:
                    credit(8, bands[i])
                for _, i in scalar:
                    credit(1, bands[i])
            continue
        require(
            len(vector) == 1 and len(scalar) == 8 and all(g == bit for g, _ in scalar) and vector[0][0] == ~bit,
            "unsupported unresolved arithmetic pair",
        )
        possible_vectors += 1
        v = vector[0][1]
        for _, a in scalar:
            credit(1, bands[a] + bands[v])
    calendars = {r: [c * (8 if r == "cumul_valu" else 1)] * horizon for r, c in CAPACITY.items()}
    if service_window is not None:
        start, stop = service_window
        for engine, calendar in calendars.items():
            if engine not in ("cumul_alu", "cumul_valu"):
                calendars[engine] = [0] * horizon
            else:
                calendar[:start] = [0] * start
                calendar[stop:] = [0] * (horizon - stop)
    keys = sorted(work)
    cohorts = [Cohort(work[k], k) for k in keys]
    result = cover(cohorts, calendars)
    if service_window is not None:
        cut = result["cut"]
        if cut is not None:
            witness = certify_windows(cohorts, calendars, cut["windows"])
            require(result["demand"] - witness["deficit"] == result["routed"], "prefix Hall upper mismatch")
        return {"window": service_window, "maximum_possible_counted_lanes": result["routed"]}
    if result["cut"]:
        windows = result["cut"]["windows"]
        witness = certify_windows(cohorts, calendars, windows)
        require(witness["deficit"] == result["demand"] - result["routed"], "independent Hall witness mismatch")
        result["cut"] = {"windows": windows, **witness}
    result.update(known_issues=dict(known), unresolved_eight_lane_choices=possible_vectors)
    return result


def scratch_profile(source, bounds, modes, ordinary):
    scratch = [r for r in source.constraints if r.name == "cumul_scratch"]
    require(
        len(scratch) == 1 and scratch[0].HasField("cumulative") and not scratch[0].enforcement_literal,
        "expected unconditional native scratch cumulative",
    )
    cumulative = scratch[0].cumulative
    require(not cumulative.capacity.vars, "variable scratch capacity")
    n = len(bounds) // 2
    compulsory = defaultdict(list)
    energetic = []
    for row, demand in zip(cumulative.intervals, cumulative.demands, strict=True):
        interval = source.constraints[row]
        require(interval.HasField("interval") and not demand.vars and demand.offset >= 0, "unsupported scratch demand")
        if not all(active(g, modes) is True for g in interval.enforcement_literal):
            continue
        start, end, size = interval.interval.start, interval.interval.end, interval.interval.size
        require(list(start.coeffs) == list(end.coeffs) == [1], "unsupported scratch endpoints")
        latest = -bounds[n + start.vars[0]] + start.offset
        earliest_end = bounds[end.vars[0]] + end.offset
        require(list(size.coeffs) == [1], "unsupported scratch size")
        start_clock, end_clock = start.vars[0], end.vars[0]
        minimum_size = max(
            bounds[size.vars[0]] + size.offset,
            max(
                (lag + end.offset - start.offset for prev, lag in ordinary.get(end_clock, ()) if prev == start_clock),
                default=0,
            ),
        )
        energetic.append((latest, earliest_end, minimum_size, demand.offset))
        for tick in range(max(FIRST, latest), min(LAST, earliest_end)):
            compulsory[tick].append((row, demand.offset))
    load, tick = max((sum(v for _, v in compulsory[tick]), tick) for tick in range(FIRST, LAST))
    return {
        "capacity": cumulative.capacity.offset,
        "maximum_compulsory_words": load,
        "tick_of_maximum": tick,
        "first_overloaded_tick": next(
            (t for t in range(FIRST, LAST) if sum(v for _, v in compulsory[t]) > cumulative.capacity.offset), None
        ),
        "intervals_at_maximum": [i for i, _ in compulsory[tick]],
        "sampled_energy": scratch_energy(energetic, cumulative.capacity.offset),
    }


def scratch_energy(jobs, capacity):
    latest, earliest_end, duration, demand = np.array(jobs, dtype=np.int64).T
    output = []
    for width in (1, 2, 4, 8, 16, 32, 64, 128, 256, 512, LAST - FIRST):
        ceiling = np.minimum(width, duration)
        best = (-1, FIRST)
        for start in range(FIRST, LAST - width + 1):
            stop = start + width
            overlap = np.maximum(0, np.minimum(ceiling, np.minimum(earliest_end - start, stop - latest)))
            best = max(best, (int(np.dot(overlap, demand)), start))
        units, start = best
        output.append({"window": [start, start + width], "word_ticks": units, "capacity": width * capacity})
    return output


def native_control(raw):
    source = cp_model_pb2.CpModelProto.FromString(raw)
    values = hint_values(source)
    require(not verify_native(source, values)["violations"], "original 883 native hint fails")
    goal = next(i for i, v in enumerate(source.variables) if v.name == "makespan")
    require(values[goal] == 883, "unexpected native control horizon")
    tasks = task_list(source)
    modes = {max(g, ~g): values[max(g, ~g)] for _, _, g in tasks if g is not None}
    dates = {i: values[q] for i, (_, q, g) in enumerate(tasks) if active(g, modes)}
    result = routed(tasks, values + [-v for v in values], {}, modes, dates, False, horizon=883)
    require(result["routed"] == result["demand"], "original native hint cannot route")
    return {"case": "verified_native_883_control", "routes": result, "original_assignment_replayed": True}


def main():
    modes, dates, digest, startup = original_coordinates()
    raw = read_model(SOURCE)
    native_tasks = task_list(cp_model_pb2.CpModelProto.FromString(raw))
    issued_guards = {max(g, ~g) for i in startup[1] if (g := native_tasks[i][2]) is not None}
    source_modes = {i: startup[0][i] for i in sorted(issued_guards)}
    arms = (
        ("fixed_endpoint_membership", modes, dates, True),
        ("positive_endpoint_pins_only", modes, dates, False),
        ("positive_startup_pins_only", *startup, False),
        ("startup_positive_events_only", source_modes, startup[1], False),
    )
    print(json.dumps(native_control(raw)), flush=True)
    for name, modes, dates, closed_endpoints in arms:
        source = cp_model_pb2.CpModelProto.FromString(raw)
        tasks = task_list(source)
        bounds, ordinary, guarded, complements = source_hull(source, tasks, modes, dates, closed_endpoints)
        bounds, changed = close_pinned_slots(
            tasks, bounds, ordinary, guarded, complements, modes, dates, closed_endpoints
        )
        routes = routed(tasks, bounds, guarded, modes, dates, closed_endpoints)
        service = [
            routed(tasks, bounds, guarded, modes, dates, closed_endpoints, service_window=(0, width))
            for width in (7, 8, 9, 10)
        ]
        print(
            json.dumps(
                {
                    "case": name,
                    "source_sha256": digest,
                    "known_modes": len(modes),
                    "pinned_issue_intervals": len(dates),
                    "resource_tightened_clocks": changed,
                    "routes": routes,
                    "prefix_service": service,
                    "scratch": scratch_profile(source, bounds, modes, ordinary),
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
