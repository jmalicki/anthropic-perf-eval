"""Price detaching width-eight consumers from immutable scratch live-outs."""

import argparse
from collections import Counter, defaultdict
import gzip
import json
from math import isfinite
from pathlib import Path

from ortools import __version__ as ortools_version
from ortools.sat.python import cp_model

from scripts.research.solver_budget import budget_stop


def build(fixture, fixed, repair, ports=False):
    model = cp_model.CpModel()
    if ports:
        horizon = fixture["horizon"]
        clocks = {}
        resources = defaultdict(list)
        for i, (old, engine, _) in enumerate(fixture["full_jobs"]):
            clock = clocks[i] = model.new_int_var(old if fixed else 0, old if fixed else horizon - 1, f"issue_{i}")
            resources[engine].append(model.new_fixed_size_interval_var(clock, 1, ""))
        for engine, intervals in resources.items():
            model.add_cumulative(intervals, [1] * len(intervals), fixture["issue_capacity"][engine])
        for i, (_, _, dependencies) in enumerate(fixture["full_jobs"]):
            for p in dependencies:
                model.add(clocks[i] >= clocks[p] + 1)
    else:
        clocks = {
            i: model.new_int_var(old if fixed else lo, old if fixed else hi, f"issue_{i}")
            for i, old, lo, hi in fixture["clock_windows"]
        }
        for src, target, lag in fixture["raw_lags"]:
            model.add(clocks[target] >= clocks[src] + lag)
    detach = {}
    handoff = {}
    for block in fixture["blocks"]:
        number = block["block"]
        cut = detach[number] = model.new_bool_var(f"detach_{number}")
        for blocker in block["blockers"]:
            # STORE reads are before the write stage of a bundle. Co-use is
            # impossible exactly when the pinned blocker is already live.
            guards = [~cut]
            if repair:
                for value in (block["anchor_version"], blocker["version"]):
                    if value not in handoff:
                        handoff[value] = model.new_bool_var(f"repair_at_boundary_{value}")
                    guards.append(~handoff[value])
            model.add(clocks[blocker["definition"]] >= clocks[block["store"]]).only_enforce_if(guards)
    model.minimize(sum(detach.values()) + sum(handoff.values()))
    return model, clocks, detach, handoff


def verify(fixture, dates, detach, handoff, fixed):
    for i, old, lo, hi in fixture["clock_windows"]:
        if not lo <= dates[i] <= hi or (fixed and dates[i] != old):
            raise ValueError("solution changes a required issue window")
    for src, target, lag in fixture["raw_lags"]:
        if dates[target] < dates[src] + lag:
            raise ValueError("solution violates a source RAW relation")
    for b in fixture["blocks"]:
        if b["block"] in detach or b["anchor_version"] in handoff:
            continue
        for blocker in b["blockers"]:
            if blocker["version"] not in handoff and dates[blocker["definition"]] < dates[b["store"]]:
                raise ValueError(f"two live values use word {blocker['word']}")


def extend_raw(fixture, partial, fixed):
    all_jobs = fixture["full_jobs"]
    dates = {}
    for i in sorted(range(len(all_jobs)), key=lambda i: (all_jobs[i][0], i)):
        old, _, parents = all_jobs[i]
        earliest = max((dates[p] + 1 for p in parents), default=0)
        date = partial.get(i, old if fixed else earliest)
        require(earliest <= date < fixture["horizon"], "projected witness does not extend through the full RAW graph")
        dates[i] = date
    return dates


def solve(fixture, fixed, repair, budget, ports=False):
    model, clocks, detach, handoff = build(fixture, fixed, repair, ports)
    if ports:
        # The independently enumerated conflict graph already gives an
        # eight-edit floor when all native output pins are immutable.
        require(not repair, "use the reduced relaxation for boundary handoff")
        model.add(sum(detach.values()) >= len(detach) - maximum_acyclic(fixture)["maximum_direct_blocks"])
        for i, (tick, _, _) in enumerate(fixture["full_jobs"]):
            model.add_hint(clocks[i], tick)
        for flag in detach.values():
            model.add_hint(flag, 1)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    solver.parameters.max_time_in_seconds = 60
    status = solver.status_name(solver.solve(model))
    r = solver.response_proto
    if status == "MODEL_INVALID":
        raise ValueError(r.solution_info)
    result = {
        "fixed_dates": fixed,
        "permit_handoff": repair,
        "retains_all_issue_ports": ports,
        "status": status,
        "deterministic_budget": budget,
        "deterministic_time": r.deterministic_time,
        "stop": budget_stop(status, r.deterministic_time, budget, r.wall_time, 60),
        "branches": r.num_branches,
        "ortools_version": ortools_version,
        "optimum": int(r.objective_value) if status == "OPTIMAL" else None,
        "bound": int(r.best_objective_bound),
    }
    if r.solution:
        dates = {i: solver.value(v) for i, v in clocks.items()}
        detached = sorted(i for i, v in detach.items() if solver.value(v))
        repaired = sorted(i for i, v in handoff.items() if solver.value(v))
        verify(fixture, dates, detached, repaired, fixed)
        if "full_jobs" in fixture:
            result["full_original_raw_graph_replayed"] = len(extend_raw(fixture, dates, fixed))
        if ports:
            census = Counter()
            for i, (_, engine, parents) in enumerate(fixture["full_jobs"]):
                t = dates[i]
                require(0 <= t < fixture["horizon"] and all(dates[p] < t for p in parents), "bad full RAW clock")
                census[engine, t] += 1
            require(
                all(value <= fixture["issue_capacity"][engine] for (engine, _), value in census.items()),
                "full assignment exceeds an issue port",
            )
        if len(detached) + len(repaired) != r.objective_value:
            raise ValueError("copy and rematerialization counts differ from objective")
        result.update({"issue_dates": dates, "detached_blocks": detached, "repaired_liveouts": repaired})
    return result


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def maximum_acyclic(fixture):
    """Independent exhaustive proof for the projected store precedence graph."""
    blocks = fixture["blocks"]
    require(len(blocks) <= 20, "too many blocks for an exhaustive control")
    paths = {(a, b): lag for a, b, lag in fixture["raw_lags"]}
    predecessors = [0] * len(blocks)
    for i, left in enumerate(blocks):
        for j, right in enumerate(blocks):
            if any(paths.get((w["definition"], right["store"]), 0) > 0 for w in left["blockers"]):
                predecessors[j] |= 1 << i
    reachable = bytearray(1 << len(blocks))
    reachable[0] = 1
    optimum = 0
    for confirmed in range(1, len(reachable)):
        remaining = confirmed
        while remaining:
            bit = remaining & -remaining
            remaining ^= bit
            if not predecessors[bit.bit_length() - 1] & confirmed and reachable[confirmed ^ bit]:
                reachable[confirmed] = 1
                if confirmed.bit_count() > optimum.bit_count():
                    optimum = confirmed
                break
    return {
        "visited_subsets": len(reachable),
        "maximum_direct_blocks": optimum.bit_count(),
        "example_direct_blocks": [b["block"] for i, b in enumerate(blocks) if optimum & (1 << i)],
    }


def independent_fixed_conflicts(fixture):
    """Find independent obligations even if any one boundary word can be repaired."""
    anchors = {b["anchor_version"] for b in fixture["blocks"]}
    candidates = {
        b["block"]: [
            w["version"]
            for w in b["blockers"]
            if w["version"] not in anchors and w["native_birth_tick"] < b["native_store_tick"]
        ]
        for b in fixture["blocks"]
    }
    by_version = {}

    def find(block, seen):
        for value in candidates[block]:
            if value in seen:
                continue
            seen.add(value)
            if value not in by_version or find(by_version[value], seen):
                by_version[value] = block
                return True
        return False

    for block in candidates:
        find(block, set())
    return sorted((block, value) for value, block in by_version.items())


def static(fixture):
    lags = {(src, target): lag for src, target, lag in fixture["raw_lags"]}
    intrinsic = {}
    measured = []
    for block in fixture["blocks"]:
        i, target = block["block"], block["store"]
        born = [x for x in block["blockers"] if x["native_birth_tick"] < block["native_store_tick"]]
        if born:
            measured.append(i)
        forced = [x["word"] for x in born if lags.get((x["definition"], target), 0) > 0]
        if forced:
            intrinsic[i] = forced
    return {
        "directly_conflicting_blocks": measured,
        "disjoint_fixed_conflicts": independent_fixed_conflicts(fixture),
        "raw_cycle_projection": maximum_acyclic(fixture),
        "positive_raw_path_witnesses": intrinsic,
        "conflicting_liveout_words": Counter(x["word"] for b in fixture["blocks"] for x in b["blockers"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--budget", type=float, default=2)
    parser.add_argument(
        "--ports", action="store_true", help="test all real issue capacities without address assignment"
    )
    args = parser.parse_args()
    if not isfinite(args.budget) or args.budget <= 0:
        parser.error("expected a positive finite deterministic budget")
    raw = args.fixture.read_bytes()
    fixture = json.loads(gzip.decompress(raw) if args.fixture.suffix == ".gz" else raw)
    print(json.dumps({"geometry": static(fixture)}), flush=True)
    if args.ports:
        print(json.dumps(solve(fixture, False, False, args.budget, ports=True)), flush=True)
        return
    for fixed in (True, False):
        for repair in (False, True):
            print(json.dumps(solve(fixture, fixed, repair, args.budget)), flush=True)


if __name__ == "__main__":
    main()
