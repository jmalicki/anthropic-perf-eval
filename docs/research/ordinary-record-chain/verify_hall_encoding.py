"""Independently replay Hall and endpoint deductions using explicit date sets."""

import argparse
import json
from pathlib import Path

from open_fixed_layout import physical_graph
from problem import SLOT_LIMITS
from verify_endpoint_windows import check


def replay(graph, windows, horizon, capacities, proof, *, assume=None):
    days = [set(range(windows[i][0], horizon - windows[i][1])) for i in range(graph.n)]
    if assume is not None:
        issue, threshold, early = assume
        days[issue] = {d for d in days[issue] if (d <= threshold) == early}
    if any(not times for times in days):
        raise ValueError("premises must leave nonempty initial windows")

    def apply_intervals(intervals):
        original = [times.copy() for times in days]
        for engine, first, last in intervals:
            if not 0 <= first <= last < horizon:
                raise ValueError("invalid resource window")
            jobs = [op.index for op in graph.ops if op.engine == engine]
            contained = {i for i in jobs if min(original[i]) >= first and max(original[i]) <= last}
            if len(contained) != capacities[engine] * (last - first + 1):
                raise ValueError("resource interval was not saturated")
            for i in set(jobs) - contained:
                days[i].difference_update(range(first, last + 1))

    def tighten_precedence():
        while True:
            changes = 0
            for (before, after), lag in graph.edges.items():
                previous = len(days[before]) + len(days[after])
                days[before] = {d for d in days[before] if d + lag <= max(days[after])}
                if not days[before]:
                    return False
                days[after] = {d for d in days[after] if d >= min(days[before]) + lag}
                if not days[after]:
                    return False
                changes += previous - len(days[before]) - len(days[after])
            if not changes:
                return True

    for step in proof["rounds"]:
        initial = sum(map(len, days))
        apply_intervals(step["saturated_intervals"])
        after_hall = sum(map(len, days))
        if not all(days) or initial - after_hall != step["removed_by_hall"]:
            raise ValueError("Hall date reduction did not replay")
        if not tighten_precedence() or after_hall - sum(map(len, days)) != step["removed_by_precedence"]:
            raise ValueError("precedence date reduction did not replay")

    conflict = proof.get("conflict")
    if conflict is None:
        return {"refuted": False, "remaining_dates": sum(map(len, days))}
    if "engine" in conflict:
        engine = conflict["engine"]
        first, last = conflict["interval"]
        if not 0 <= first <= last < horizon:
            raise ValueError("invalid terminal resource window")
        jobs = [
            op.index
            for op in graph.ops
            if op.engine == engine and min(days[op.index]) >= first and max(days[op.index]) <= last
        ]
        slots = capacities[engine] * (last - first + 1)
        if jobs != conflict["jobs"] or slots != conflict["slots"] or len(jobs) <= slots:
            raise ValueError("terminal overload did not replay")
        return {"refuted": True, "engine": engine, "interval": [first, last], "jobs": len(jobs), "slots": slots}
    apply_intervals(proof["last_intervals"])
    if all(days) and tighten_precedence():
        raise ValueError("claimed empty date domain was feasible under propagation")
    return {"refuted": True, "empty_date_domain": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("hall_log", type=Path)
    args = parser.parse_args()
    events = [json.loads(line) for line in args.hall_log.read_text().splitlines()]
    tape = json.loads(args.source.read_bytes())
    graph = physical_graph(tape)
    source_proof, windows = check(tape, include_windows=True)
    if source_proof != events[0].get("source_window_proof"):
        raise ValueError("wrong source graph or resource windows")
    splits = {}
    for event in events[1:]:
        if "split" in event:
            splits[event["horizon"]] = event["split"]
        if "propagation" not in event:
            continue
        horizon = event["horizon"]
        assume = (*splits[horizon], event["early"]) if "early" in event else None
        checked = replay(graph, windows, horizon, SLOT_LIMITS, event["propagation"], assume=assume)
        print(json.dumps({"horizon": horizon, "assume": assume} | checked), flush=True)


if __name__ == "__main__":
    main()
