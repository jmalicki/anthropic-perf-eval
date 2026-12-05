"""Certify a makespan floor from mandatory issue clocks in one engine."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from endpoint import close_bounds, read_model, require, signed_precedences
from prefix import CAPACITY, task_list
from threshold_objective import linear, makespan_index

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / "cpsat-lab-reduced/native-model.pb.gz"
SOURCE_SHA = "31bcaec9d6c5e9a5aa1aa1503ed7e790d4160528a0addb99c9af8d5781bb1608"
WITNESS = HERE / "optional-pair-native-witness/witness.json.gz"
WITNESS_SHA = "4fc1f9f9b6d310eda263d545878fae2a5e1fe7e0419eb28a4c10181a5d3c2b94"


def bounds(model, goal):
    """Bound clocks from launch and drain using only unguarded source rows."""
    _, direct, edges, _ = signed_precedences(model)
    absolute = close_bounds(direct.copy(), edges, {})
    n = len(model.variables)
    lower, upper = absolute[goal], -absolute[n + goal]

    # For a source clock c, both lower bounds on c - M and on M - c
    # follow from the source domain hulls. A difference of two clocks
    # is invariant under the common subtraction of M.
    require(
        all((target < n) == (source < n) for target, terms in edges.items() for source, _ in terms),
        "expected same-sign difference edges",
    )
    relative = [value - upper for value in absolute[:n]] + [value + lower for value in absolute[n:]]
    relative[goal] = relative[n + goal] = 0
    close_bounds(relative, edges, {})
    return absolute[:n], relative[n:]


def best_window(issues, capacity):
    """Maximize release + finish lag - 1 + required ticks over all cohorts."""
    require(bool(issues), "engine has no mandatory issue clocks")
    best = None
    for release in sorted({release for release, _ in issues.values()}):
        deadlines = Counter(lag for earliest, lag in issues.values() if earliest >= release)
        count = 0
        for lag in sorted(deadlines, reverse=True):
            count += deadlines[lag]
            ticks = (count + capacity - 1) // capacity
            floor = release + lag - 1 + ticks
            candidate = (floor, count, release, lag)
            if best is None or candidate > best:
                best = candidate
    return best


def certify(source, engine):
    goal = makespan_index(source)
    release, lag = bounds(source, goal)
    capacity = CAPACITY[engine]
    # Deduplicate clocks. Each retained clock has a mandatory unit-demand
    # interval in the verified cumulative and thus requires one issue slot.
    clocks = {clock for name, clock, guard in task_list(source) if name == engine and guard is None}
    issues = {clock: (release[clock], lag[clock]) for clock in clocks}
    floor, count, start, end_lag = best_window(issues, capacity)
    cohort = [
        {"clock": clock, "name": source.variables[clock].name, "release": r, "finish_lag": d}
        for clock, (r, d) in sorted(issues.items())
        if r >= start and d >= end_lag
    ]
    require(len(cohort) == count, "cohort does not match the selected window")
    return goal, {
        "engine": engine,
        "capacity": capacity,
        "mandatory_distinct_clocks": len(clocks),
        "temporal_floor": release[goal],
        "release": start,
        "finish_lag": end_lag,
        "count": count,
        "floor": floor,
        "cohort": cohort,
    }


def verify_reduced_witness(source, goal, certificate):
    from joint_flow import replay

    packed = WITNESS.read_bytes()
    require(sha256(packed).hexdigest() == WITNESS_SHA, "archived witness digest differs")
    witness = json.loads(gzip.decompress(packed))
    assignment = witness["assignment"]
    require(
        witness["source_sha256"] == SOURCE_SHA
        and witness["objective"] == assignment[goal] == 79
        and not replay(source, assignment)["violations"],
        "79-cycle assignment failed original replay",
    )
    require(assignment[goal] >= certificate["floor"], "witness violates generated makespan floor")
    starts = [assignment[item["clock"]] for item in certificate["cohort"]]
    require(
        max(Counter(starts).values()) <= certificate["capacity"]
        and min(starts) >= certificate["release"]
        and max(starts) <= assignment[goal] - certificate["finish_lag"],
        "witness violates certified issue band",
    )
    return {
        "compressed_sha256": WITNESS_SHA,
        "makespan": assignment[goal],
        "issue_histogram": dict(sorted(Counter(starts).items())),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="scan a different uncompressed or gzip-compressed export")
    parser.add_argument("--engine", choices=CAPACITY, default="cumul_load")
    parser.add_argument("--budget", type=float, help="run a matched unrestricted solve at this deterministic budget")
    args = parser.parse_args()
    raw = read_model(args.source or SOURCE)
    source_sha = sha256(raw).hexdigest()
    if args.source is None:
        require(source_sha == SOURCE_SHA, "archived source digest differs")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    goal, certificate = certify(source, args.engine)
    report = {
        "source_sha256": source_sha,
        "source_makespan_domain": list(source.variables[goal].domain),
        "source_hint_makespan": dict(zip(source.solution_hint.vars, source.solution_hint.values, strict=True)).get(
            goal
        ),
        "certificate": certificate,
    }
    if source_sha == SOURCE_SHA and args.engine == "cumul_load":
        require(
            (certificate["release"], certificate["finish_lag"], certificate["count"], certificate["floor"])
            == (51, 13, 32, 79),
            "reduced LOAD certificate differs",
        )
        report["original_witness_replay"] = verify_reduced_witness(source, goal, certificate)

    if args.budget is not None:
        from cpsat_lab import compare_proof_effort

        candidate = cp_model_pb2.CpModelProto.FromString(raw)
        linear(candidate, "mandatory_issue_window_floor", goal, certificate["floor"], (1 << 63) - 1)
        edited_prefix = cp_model_pb2.CpModelProto()
        edited_prefix.CopyFrom(candidate)
        del edited_prefix.constraints[-1]
        require(edited_prefix == source, "candidate must differ by exactly one implied row")
        report["comparison"] = compare_proof_effort(raw, candidate, deterministic_budget=args.budget)
    print(json.dumps(report, indent=2), flush=True)


if __name__ == "__main__":
    main()
