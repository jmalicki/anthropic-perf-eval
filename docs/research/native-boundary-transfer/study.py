"""Replay fixed-mode native issue and signed-precedence calendars sharing time bins."""

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from hashlib import sha256
import heapq
import json
from pathlib import Path
import sys

RESEARCH = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(RESEARCH / "native-proof-strength"), str(RESEARCH.parents[1])]
from ortools.sat import cp_model_pb2

from choice_lags import add_choice_lags
from endpoint import close_bounds, objective_cap, read_model, require, tighten
from prefix import CAPACITY, task_list
from scripts.research.cpsat_schedule_crossover import verify_assignment


def signed_graph(raw, donor, horizon):
    model = cp_model_pb2.CpModelProto.FromString(raw)
    verify_assignment(model, donor)
    n = len(model.variables)
    goal = objective_cap(model, horizon)
    domain = model.variables[goal].domain
    require(
        any(lo <= horizon <= hi for lo, hi in zip(domain[::2], domain[1::2], strict=True)),
        "target outside original makespan domain",
    )
    model.variables[goal].domain[:] = [horizon, horizon]
    bits = {i for i, v in enumerate(model.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(model, bits)
    for i in bits:
        model.variables[i].domain[:] = [donor[i], donor[i]]
    _, _, bounds, ordinary, guarded, _ = tighten(model)
    edges = defaultdict(set, {q: set(terms) for q, terms in ordinary.items()})
    for q, arms in guarded.items():
        for g, terms in arms.items():
            if donor[max(g, ~g)] == int(g >= 0):
                edges[q].update(terms)
    require(all((q < n) == (p < n) for q, terms in edges.items() for p, _ in terms), "mixed signed coordinates")
    close_bounds(bounds, edges, {})
    entries = [(q, r) for r, q, g in task_list(model) if g is None or donor[max(g, ~g)] == int(g >= 0)]
    jobs = dict(entries)
    require(len(jobs) == len(entries), "multiple active jobs at the same start clock")
    return n, goal, bounds, edges, jobs


def active_edges(n, bounds, signed, jobs):
    # The nonnegative slack of a precedence edge is the shortest-path cost.
    # Traversal stops at the first active issue, so intermediate clocks are
    # projected out while every distinct active source/target keeps its greatest lag.
    outgoing = defaultdict(dict)
    for q, terms in signed.items():
        if q >= n:
            continue
        for p, lag in terms:
            slack = bounds[q] - bounds[p] - lag
            require(slack >= 0, "negative path cost")
            outgoing[p][q] = min(slack, outgoing[p].get(q, slack))
    for p in jobs:
        frontier = [(0, p)]
        lowest = {p: 0}
        while frontier:
            cost, q = heapq.heappop(frontier)
            if cost != lowest[q]:
                continue
            if q in jobs and q != p:
                yield p, q, bounds[q] - bounds[p] - cost
                continue
            for v, slack in outgoing.get(q, {}).items():
                new = cost + slack
                if v not in lowest or new < lowest[v]:
                    lowest[v] = new
                    heapq.heappush(frontier, (new, v))


def audit(raw, donor_bytes, date_bytes, horizon, width=None, boundaries=(), prefix_events=None, tail_width=0):
    if width is not None:
        require(not boundaries and 0 < width < horizon, "expected a positive proper bin width")
        cuts = list(range(width, horizon, width))
    else:
        cuts = list(boundaries)
        require(
            bool(cuts) and cuts == sorted(set(cuts)) and 0 < cuts[0] <= cuts[-1] < horizon,
            "expected distinct interior boundaries in increasing order",
        )
    require(0 <= tail_width < horizon, "invalid terminal width")
    donor = json.loads(donor_bytes)
    n, goal, bounds, signed, jobs = signed_graph(raw, donor, horizon)
    rows = json.loads(date_bytes)
    require(
        isinstance(rows, list)
        and all(isinstance(row, list) and len(row) == 2 and all(type(x) is int for x in row) for row in rows),
        "expected integer job/date pairs",
    )
    dates = dict(rows)
    require(len(rows) == len(dates) and dates.keys() == jobs.keys(), "wrong active clock identities")
    require(
        all(0 <= t < horizon and bounds[q] <= t <= -bounds[n + q] for q, t in dates.items()),
        "date outside fixed-mode hull",
    )
    occupied = Counter((jobs[q], t) for q, t in dates.items())
    require(all(num <= CAPACITY[r] for (r, _), num in occupied.items()), "resource overload")
    cell = {q: bisect_right(cuts, t) for q, t in dates.items()}
    split = [0, *cuts, horizon]
    clipped = bounds.copy()
    for q, i in cell.items():
        clipped[q] = max(clipped[q], split[i])
        clipped[n + q] = max(clipped[n + q], 1 - split[i + 1])
    endpoint_stats = {}
    if prefix_events is not None:
        prefix = json.loads(prefix_events)
        construction = prefix["construction"]
        require(
            construction["source_sha256"] == sha256(raw).hexdigest() and construction["horizon"] == horizon,
            "prefix witness belongs to another source or horizon",
        )
        w = construction["width"]
        require(type(w) is int and 0 < w < min(cuts), "invalid prefix width")
        from fixed_donor_startup import build as build_startup, replay as replay_startup

        startup, source, tasks, guards, charges, symbols, rebuilt = build_startup(w, raw)
        require(rebuilt == construction, "prefix proof metadata differs from the reconstructed projection")
        native = cp_model_pb2.CpModelProto.FromString(raw)
        require(
            all(
                list(source.variables[i].domain) == [donor[i], donor[i]]
                for i, v in enumerate(native.variables)
                if list(v.domain) == [0, 1]
            ),
            "prefix and calendar use different native modes",
        )
        actual = replay_startup(startup, source, tasks, guards, charges, symbols, prefix["assignment"], w)
        require(actual == prefix["witness"], "projected startup assignment disagrees with recorded events")
        endpoint_stats["prefix_witness_sha256"] = sha256(prefix_events).hexdigest()
        early = {q: t for q, t in dates.items() if t < w}
        expected = [(ev["source_clock"], ev["tick"], ev["engine"]) for ev in prefix["witness"]["calendar"]]
        require(
            len(expected) == len(early) and set(expected) == {(q, t, jobs[q]) for q, t in early.items()},
            "prefix events differ from the projected witness",
        )
        for q, t in dates.items():
            if q in early:
                clipped[q], clipped[n + q] = max(clipped[q], t), max(clipped[n + q], -t)
            else:
                clipped[q] = max(clipped[q], w)
        # If no issue outside this prefix's set is allowed before w, which
        # remaining issue clocks could release at w? Leave all member dates free.
        delayed = bounds.copy()
        for q in jobs.keys() - early.keys():
            delayed[q] = max(delayed[q], w)
        close_bounds(delayed, signed, {})
        possible = {r: sum(delayed[q] <= w for q, resource in jobs.items() if resource == r) for r in CAPACITY}
        other = {
            r: [q for q, resource in jobs.items() if resource == r and q not in early and delayed[q] <= w]
            for r in ("cumul_alu", "cumul_valu")
        }
        endpoint_stats.update(
            prefix_width=w,
            pinned_prefix_jobs=len(early),
            prefix_issue_set_upper_by_next_tick=possible,
            other_alu_valu_eligible=other,
        )
    if tail_width:
        late = {q: t for q, t in dates.items() if t >= horizon - tail_width}
        donor_late = {q: donor[q] - donor[goal] + horizon for q in jobs if donor[q] >= donor[goal] - tail_width}
        require(late == donor_late, "terminal issue identities or translated dates differ from donor")
        for q, t in dates.items():
            if q in late:
                clipped[q], clipped[n + q] = max(clipped[q], t), max(clipped[n + q], -t)
            else:
                clipped[n + q] = max(clipped[n + q], 1 + tail_width - horizon)
        endpoint_stats.update(tail_width=tail_width, pinned_tail_jobs=len(late))
    close_bounds(clipped, signed, {})
    # Reconstruct a single set of original coordinates and check both signed
    # arithmetic directions on those same values.
    values = clipped[:n]
    signed_values = [*values, *(-v for v in values)]
    require(
        all(signed_values[q] >= signed_values[p] + lag for q, terms in signed.items() for p, lag in terms),
        "bin lift does not satisfy all signed precedences",
    )
    require(all(bounds[q] <= v <= -bounds[n + q] for q, v in enumerate(values)), "invalid lift window")
    require(all(cell[q] == bisect_right(cuts, values[q]) for q in jobs), "lift changes an issue's bin")
    cross = Counter()
    failures = Counter()
    for p, q, lag in active_edges(n, bounds, signed, jobs):
        same = cell[p] == cell[q]
        cross[same] += 1
        if dates[p] + lag > dates[q]:
            failures[same] += 1
        # If q has started by b-1, p must have started by b-1-lag.
        # If p starts at b or later, q cannot start before b+lag.
        # Only boundaries immediately adjacent to the endpoints can bind.
        i, j = cell[p], cell[q]
        require(j == len(cuts) or dates[p] + lag < cuts[j], "early consumer threshold fails")
        require(i == 0 or dates[q] >= cuts[i - 1] + lag, "late producer threshold fails")
    require(not failures[False], "cross-bin issue lag fails on the resource dates")
    counts = {
        r: [sum(num for (engine, t), num in occupied.items() if engine == r and t < b) for b in cuts] for r in CAPACITY
    }
    return {
        **endpoint_stats,
        "source_sha256": sha256(raw).hexdigest(),
        "donor_sha256": sha256(donor_bytes).hexdigest(),
        "dates_sha256": sha256(date_bytes).hexdigest(),
        "source_witness_horizon": donor[goal],
        "horizon": horizon,
        "width": width,
        "cuts": cuts,
        "active_jobs": len(jobs),
        "engine_counts": dict(Counter(jobs.values())),
        "cumulative_counts": counts,
        "valu_deficit_from_full": [
            b * CAPACITY["cumul_valu"] - c for b, c in zip(cuts, counts["cumul_valu"], strict=True)
        ],
        "signed_coordinates": n,
        "signed_edges_checked": sum(map(len, signed.values())),
        "same_bin_active_edges": cross[True],
        "cross_bin_active_edges": cross[False],
        "violated_same_bin_edges": failures[True],
        "violated_cross_bin_edges": failures[False],
        "signed_lift_sha256": sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest(),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("donor", type=Path)
    parser.add_argument("dates", type=Path)
    parser.add_argument("--horizon", required=True, type=int)
    bins = parser.add_mutually_exclusive_group(required=True)
    bins.add_argument("--width", type=int)
    bins.add_argument("--boundaries", type=int, nargs="+")
    parser.add_argument("--prefix-witness", type=Path)
    parser.add_argument("--tail-width", type=int, default=0)
    args = parser.parse_args()
    print(
        json.dumps(
            audit(
                read_model(args.source),
                read_model(args.donor),
                read_model(args.dates),
                args.horizon,
                args.width,
                args.boundaries or (),
                read_model(args.prefix_witness) if args.prefix_witness else None,
                args.tail_width,
            ),
            indent=2,
        )
    )
