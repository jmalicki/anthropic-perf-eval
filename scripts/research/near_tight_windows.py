"""Check or discover precedence cuts from near-tight fixed-issue windows."""

from collections import defaultdict
from dataclasses import replace
from heapq import heapify, heappop, heappush

from scripts.kernel_lift import CAP, asap, condense, heights
from scripts.research.issue_capacity_windows import _overload
from scripts.research.retiming_windows import price_issue_domains
from scripts.research.window_escape import _incoming_lags, _operations


def _reverse(graph):
    return condense(replace(graph, edges={(j, i): lag for (i, j), lag in graph.edges.items()}))


def _jobs_by_engine(graph, excluded):
    jobs = defaultdict(list)
    for i, op in enumerate(graph.ops):
        if i not in excluded:
            jobs[op.engine].append(i)
    return jobs


def verify_near_tight_proof(graph, proof, *, excluded=()):
    """Check issue-window deductions on the supplied graph and fixed engines.

    With s spare slots, any s+1 one-sided candidates force at least one
    escape. The minimum path lag over the candidates bounds a common
    predecessor (left escape) or successor (right escape). Distinct issue
    identities count separately even when they share a co-issue group.
    """
    horizon = proof["horizon"]
    if type(horizon) is not int or horizon < 1:
        raise ValueError("invalid proof horizon")
    groups = condense(graph)
    reverse = _reverse(graph)
    lo = asap(graph, groups)
    hi = [horizon - tail for tail in heights(graph, groups)]
    eligible = _jobs_by_engine(graph, set(excluded))
    for stage in proof["rounds"]:
        cutoffs = []
        for row in stage:
            engine, first, last = row["window"]
            op = row["op"]
            side = row["side"]
            _operations(graph, [op])
            if (
                engine not in CAP
                or type(first) is not int
                or type(last) is not int
                or not 0 <= first <= last < horizon
                or side not in ("left", "right")
            ):
                raise ValueError("invalid escape window")
            members = eligible[engine]
            inside = sum(first <= lo[i] <= hi[i] <= last for i in members)
            spare = CAP[engine] * (last - first + 1) - inside
            escapes = _operations(graph, row["escapes"])
            if not 0 <= spare < len(escapes):
                raise ValueError("escape count does not exceed the window's spare slots")
            direction = groups if side == "left" else reverse
            for i in escapes:
                one_sided = lo[i] < first <= hi[i] <= last if side == "left" else first <= lo[i] <= last < hi[i]
                if i not in members or not one_sided:
                    raise ValueError("escape candidate lacks a mandatory one-sided issue window")
            paths = [_incoming_lags(direction, direction.group[i]) for i in escapes]
            distances = [path.get(direction.group[op]) for path in paths]
            if None in distances:
                raise ValueError("cut operation lacks a path to or from every candidate")
            lag = min(distances)
            # Right escapes start after the inclusive last tick. A lag of
            # zero still forces the common successor strictly after it.
            tick = first - 1 - lag if side == "left" else last + lag
            cutoffs.append({"operations": [op], "at_or_before": side == "left", "tick": tick})
        lo, hi = price_issue_domains(groups, lo, hi, cutoffs)

    if "empty" in proof:
        op = proof["empty"]
        _operations(graph, [op])
        if lo[op] <= hi[op]:
            raise ValueError("proof does not empty the specified issue domain")
        return {"bound": horizon + 1, "empty": op}

    engine, first, last, issues = proof["overload"]
    if engine not in CAP or type(first) is not int or type(last) is not int or not 0 <= first <= last < horizon:
        raise ValueError("invalid final overload window")
    issues = _operations(graph, issues)
    capacity = CAP[engine] * (last - first + 1)
    members = set(eligible[engine])
    if len(issues) <= capacity or any(i not in members or not first <= lo[i] <= hi[i] <= last for i in issues):
        raise ValueError("final issue domains do not overload the window")
    return {
        "bound": horizon + 1,
        "engine": engine,
        "first_tick": first,
        "last_tick": last,
        "required_issues": len(issues),
        "available_slots": capacity,
    }


def _near_tight_windows(jobs, capacity, max_spare):
    import numpy as np

    releases = defaultdict(list)
    for head, tail, _ in jobs:
        releases[head].append(tail)
    deadlines = np.array(sorted({tail for _, tail, _ in jobs}), dtype=np.int64)
    column = {int(tail): col for col, tail in enumerate(deadlines)}
    due = np.zeros(len(deadlines), dtype=np.int64)
    for first in sorted(releases, reverse=True):
        for tail in releases[first]:
            due[column[tail]] += 1
        work = np.cumsum(due)
        spare = capacity * (deadlines - first + 1) - work
        candidates = np.flatnonzero((deadlines >= first) & (work > 0) & (0 <= spare) & (spare <= max_spare))
        for col in candidates:
            yield first, int(deadlines[col]), int(spare[col])


def _common_paths(groups, ranks, issues, count):
    """Find the strongest count distinct paths to candidate issues per group."""
    paths = {}
    pending = []

    def add(group, issue, distance):
        if group not in paths:
            paths[group] = {}
            heappush(pending, (-ranks[group], group))
        nearest = paths[group]
        nearest[issue] = max(nearest.get(issue, -1), distance)
        if len(nearest) > count:
            del nearest[min(nearest, key=lambda i: (nearest[i], -i))]

    for i in issues:
        add(groups.group[i], i, 0)
    while pending:
        _, group = heappop(pending)
        best = paths[group]
        if len(best) == count:
            yield groups.members[group][0], sorted(best), min(best.values())
        for parent, lag in groups.preds[group]:
            for issue, distance in best.items():
                add(parent, issue, distance + lag)


def find_near_tight_proof(graph, horizon, *, max_spare=4, excluded=()):
    """Return a checked-proof candidate, or None if these windows stall."""
    if type(horizon) is not int or horizon < 1 or type(max_spare) is not int or max_spare < 0:
        raise ValueError("invalid proof horizon or slack limit")
    excluded = set(excluded)
    groups = condense(graph)
    reverse = _reverse(graph)
    ranks = {id(c): {group: pos for pos, group in enumerate(c.order)} for c in (groups, reverse)}
    lo, hi = asap(graph, groups), [horizon - tail for tail in heights(graph, groups)]
    eligible = _jobs_by_engine(graph, excluded)
    proof = {"horizon": horizon, "rounds": []}
    while True:
        empty = next((i for i, (a, b) in enumerate(zip(lo, hi, strict=True)) if a > b), None)
        if empty is not None:
            return proof | {"empty": empty}
        best = {}
        for engine, members in eligible.items():
            jobs = [(lo[i], hi[i], i) for i in members]
            if conflict := _overload(jobs, CAP[engine]):
                first, last, issues = conflict
                return proof | {"overload": [engine, first, last, issues]}
            for first, last, spare in _near_tight_windows(jobs, CAP[engine], max_spare):
                left = [i for a, b, i in jobs if a < first <= b <= last]
                right = [i for a, b, i in jobs if first <= a <= last < b]
                for side, direction, candidates in (("left", groups, left), ("right", reverse, right)):
                    count = spare + 1
                    if len(candidates) < count:
                        continue
                    for op, escapes, lag in _common_paths(direction, ranks[id(direction)], candidates, count):
                        tick = first - 1 - lag if side == "left" else last + lag
                        default = hi[op] if side == "left" else lo[op] - 1
                        previous = best.get((op, side), (default, None))[0]
                        if tick < previous if side == "left" else tick > previous:
                            best[op, side] = (
                                tick,
                                {"op": op, "side": side, "window": [engine, first, last], "escapes": escapes},
                            )
        if not best:
            return None
        proof["rounds"].append([row for _, row in best.values()])
        cutoffs = [
            {"operations": [op], "at_or_before": side == "left", "tick": tick} for (op, side), (tick, _) in best.items()
        ]
        lo, hi = price_issue_domains(groups, lo, hi, cutoffs)


def main():
    import argparse
    import json
    from pathlib import Path

    from scripts.research.constant_issue_repair import instruction_digest
    from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape
    from verification.memory_alias import load_kernel

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--horizon", type=int, help="discover a proof excluding this many cycles")
    mode.add_argument("--proof", type=Path, help="verify a previously discovered proof")
    parser.add_argument("--write-proof", type=Path, help="save a discovered proof to a new file")
    args = parser.parse_args()
    if args.write_proof and args.horizon is None:
        parser.error("--write-proof requires --horizon")
    code, layout = load_kernel(args.tape)
    digest = instruction_digest(code)
    if args.proof:
        proof = json.loads(args.proof.read_bytes())
        if proof["sha256"] != digest:
            raise ValueError("tape digest differs from the proof's source")
    graph = lift_tape(code, [layout, ExtendedHeader(layout.forest_height, layout.batch_size, layout.rounds)])
    if args.horizon is not None:
        proof = find_near_tight_proof(graph, args.horizon)
        if proof is None:
            print(json.dumps({"sha256": digest, "status": "unproved", "horizon": args.horizon}))
            return
        proof["sha256"] = digest
    verdict = verify_near_tight_proof(graph, proof)
    if args.write_proof:
        with args.write_proof.open("x") as dest:
            json.dump(proof, dest, indent=2)
            dest.write("\n")
    print(json.dumps({"sha256": digest, "status": "proved", "horizon": proof["horizon"], **verdict}))


if __name__ == "__main__":
    main()
