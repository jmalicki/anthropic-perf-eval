"""Check whether joint endpoint and guard assignments survive interior engine Hall windows."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from project import edf, enabled, window_stats
from endpoint import close_bounds, objective_cap, read_model, require, tighten
from prefix import CAPACITY, task_list


def prepare(raw, horizon):
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    makespan = objective_cap(proto, horizon)
    n = len(proto.variables)
    hint = dict(zip(proto.solution_hint.vars, proto.solution_hint.values, strict=True))
    require(makespan in hint and horizon <= hint[makespan], "target exceeds original makespan hint")
    _, _, bounds, ordinary, guarded, _ = tighten(proto)
    tasks = task_list(proto)
    for target, arms in guarded.items():
        for literal, arcs in arms.items():
            if enabled(hint, literal):
                ordinary[target].update(arcs)
    bounds[makespan] = max(bounds[makespan], horizon)
    bounds = close_bounds(bounds, ordinary, {})
    active = [(resource, clock) for resource, clock, literal in tasks if enabled(hint, literal)]
    require(len({clock for _, clock in active}) == len(active), "active issues must have distinct clocks")
    require(all(0 <= hint[clock] < hint[makespan] for _, clock in active), "hinted issue lies outside hinted horizon")
    return proto, hint, hint[makespan], bounds, ordinary, active


def endpoint_anchor(bounds, ordinary, active, hint, original, horizon, prefix, suffix):
    require(0 <= prefix and 0 <= suffix and prefix + suffix < horizon, "nonempty middle required")
    n = len(bounds) // 2
    middle_end = horizon - suffix
    shift = original - horizon
    anchored = bounds.copy()
    by_region = {"prefix": Counter(), "middle": Counter(), "suffix": Counter()}
    for engine, clock in active:
        issue = hint[clock]
        if issue < prefix:
            lo = hi = issue
            region = "prefix"
        elif issue >= original - suffix:
            lo = hi = issue - shift
            region = "suffix"
        else:
            lo, hi = prefix, middle_end - 1
            region = "middle"
        by_region[region][engine] += 1
        anchored[clock] = max(anchored[clock], lo)
        anchored[n + clock] = max(anchored[n + clock], -hi)
    if any(anchored[i] > -anchored[n + i] for i in range(n)):
        fail = next(i for i in range(n) if anchored[i] > -anchored[n + i])
        return by_region, None, f"empty direct anchor at index {fail}"
    try:
        return by_region, close_bounds(anchored, ordinary, {}), None
    except ValueError as error:
        return by_region, None, str(error)


def check_calendars(active, bounds, horizon):
    n = len(bounds) // 2
    by_engine = defaultdict(list)
    for engine, clock in active:
        by_engine[engine].append((bounds[clock], -bounds[n + clock], clock))
    checks = {}
    for engine, capacity in CAPACITY.items():
        issues = by_engine[engine]
        require(all(0 <= lo <= hi < horizon for lo, hi, _ in issues), "expected bounded unit issue hull")
        stats = window_stats(issues, horizon, capacity)
        assignment = edf(issues, horizon, capacity)
        require((assignment is None) == bool(stats["overloaded_windows"]), "EDF and Hall counts disagree")
        record = {"issues": len(issues), **stats}
        if assignment is not None:
            clock_times = dict(assignment)
            require(assignment and len(assignment) == len(issues), "missing issue time")
            require(all(lo <= clock_times[clock] <= hi for lo, hi, clock in issues), "issue missed its hull")
            require(max(Counter(clock_times.values()).values()) <= capacity, "engine capacity exceeded")
            record["witness_sha256"] = sha256(
                json.dumps(sorted(assignment), separators=(",", ":")).encode()
            ).hexdigest()
        checks[engine] = record
    return checks


def study(raw, horizon, widths):
    proto, hint, original, bounds, ordinary, active = prepare(raw, horizon)
    for prefix, suffix in widths:
        regions, anchored, failure = endpoint_anchor(bounds, ordinary, active, hint, original, horizon, prefix, suffix)
        last_stores = sorted(
            proto.variables[clock].name
            for engine, clock in active
            if engine == "cumul_store" and hint[clock] == original - 1 and suffix
        )
        yield {
            "source_sha256": sha256(raw).hexdigest(),
            "makespan_hint": original,
            "makespan_target": horizon,
            "prefix": prefix,
            "suffix": suffix,
            "last_store_clocks": last_stores,
            "regions": regions,
            "closure_failure": failure,
            "engines": check_calendars(active, anchored, horizon) if anchored is not None else None,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--horizon", type=int, default=882)
    parser.add_argument("--endpoints", type=int, nargs=2, metavar=("PREFIX", "SUFFIX"), action="append", required=True)
    args = parser.parse_args()
    for record in study(read_model(args.source), args.horizon, args.endpoints):
        print(json.dumps(record, sort_keys=True))


if __name__ == "__main__":
    main()
