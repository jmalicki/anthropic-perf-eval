"""Fixed-tuple active-clock issue calendar, without hard distance-to-guide bounds."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

from cpsat_lab._model import snapshot, validate_budget
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
from s907_guide_replay import DATES_SHA, POINT_SHA, active_edges, read_archive
from scratch_coordinate_replay import fixed_modes
from unconditioned_startup_service import (
    CAPACITY,
    H,
    HERE,
    NATIVE_SOURCE_SHA,
    WIDTH,
    active,
    add_choice_lags,
    endpoint_network,
    objective_cap,
    read_model,
    require,
    task_list,
)


def build():
    raw = read_model(HERE / "native-control.pb.gz")
    require(sha256(raw).hexdigest() == NATIVE_SOURCE_SHA, "wrong native source")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    point = read_archive("unconditioned-startup-point.json.gz", POINT_SHA)
    guide = {int(k): v for k, v in read_archive("s907-guide-dates.json.gz", DATES_SHA)["repaired"].items()}
    modes = point["original_values"]
    binary = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
    require(binary == set(point["binary_source_ids"]), "binary source mismatch")
    index = {v.name: i for i, v in enumerate(source.variables)}
    require(modes[index["makespan"]] == H and modes[index["total_shifted_ops"]] == 907, "tuple mismatch")
    fixed, total = fixed_modes(source, modes)
    require(fixed[total] == 907, "shift mode count mismatch")
    add_choice_lags(source, binary)
    objective_cap(source, H)
    tasks = task_list(source)
    jobs = {clock: engine for engine, clock, guard in tasks if active(guard, modes)}
    require(len(jobs) == sum(active(guard, modes) for _, _, guard in tasks), "repeated active clock")
    require(jobs.keys() == guide.keys() == set(point["active_issue_clock_ids"]), "active clocks mismatch")
    original = {i: modes[i] for i in jobs}
    bounds, signed = endpoint_network(source, tasks, modes, original)
    n = len(source.variables)
    edges = list(active_edges(n, bounds, signed, jobs))
    require(len(edges) == 98188 and len(jobs) == 18376, "unexpected graph")
    require(sum(guide[b] < guide[a] + lag for a, b, lag in edges) == 304, "guide edge replay changed")
    model = cp_model.CpModel()
    clocks = {i: model.new_int_var(bounds[i], -bounds[n + i], f"issue_{i}") for i in sorted(jobs)}
    for a, b, lag in edges:
        model.add(clocks[b] >= clocks[a] + lag)
    intervals = defaultdict(list)
    for i in sorted(jobs):
        intervals[jobs[i]].append(model.new_fixed_size_interval_var(clocks[i], 1, f"issue_interval_{i}"))
        model.add_hint(clocks[i], guide[i])
    for resource, cap in CAPACITY.items():
        model.add_cumulative(intervals[resource], [1] * len(intervals[resource]), cap)
    require(not model.validate(), model.validate())
    return model, clocks, jobs, edges, original


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--export", type=Path, required=True)
    parser.add_argument("--solve", action="store_true")
    parser.add_argument("--dtime", type=float, default=8)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--no-repair", action="store_true")
    args = parser.parse_args()
    validate_budget(args.dtime)
    require(args.workers > 0, "workers must be positive")
    args.export.mkdir(parents=True, exist_ok=False)
    model, clocks, jobs, edges, original = build()
    data = snapshot(model)
    with (args.export / "model.pb").open("xb") as f:
        f.write(data)
    metadata = {
        "source_sha256": NATIVE_SOURCE_SHA,
        "model_sha256": sha256(data).hexdigest(),
        "active_clocks": len(clocks),
        "projected_edges": len(edges),
        "resource_counts": dict(Counter(jobs.values())),
        "horizon": H,
        "fixed_endpoints": sum(not WIDTH <= t < H - 3 for t in original.values()),
        "guide": "repaired, hint only",
        "distance_restrictions": False,
    }
    print(json.dumps(metadata), flush=True)
    if not args.solve:
        return
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = args.workers
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = args.dtime
    solver.parameters.repair_hint = not args.no_repair
    solver.parameters.hint_conflict_limit = 10 if args.no_repair else 10000
    solver.parameters.log_search_progress = True
    status = solver.solve(model)
    response = solver.response_proto
    report = metadata | {
        "status": solver.status_name(status),
        "deterministic_budget": args.dtime,
        "deterministic_time": response.deterministic_time,
        "wall_time": response.wall_time,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
        "binary_propagations": response.num_binary_propagations,
        "integer_propagations": response.num_integer_propagations,
        "lp_iterations": response.num_lp_iterations,
        "repair_hint": solver.parameters.repair_hint,
        "hint_conflict_limit": solver.parameters.hint_conflict_limit,
    }
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        dates_int = {i: solver.value(clock) for i, clock in clocks.items()}
        require(all(dates_int[b] >= dates_int[a] + lag for a, b, lag in edges), "projected span replay failed")
        occupancy = Counter((jobs[i], t) for i, t in dates_int.items())
        require(all(count <= CAPACITY[engine] for (engine, _), count in occupancy.items()), "issue capacity failed")
        require(
            all(dates_int[i] == tick for i, tick in original.items() if not WIDTH <= tick < H - 3),
            "fixed endpoint changed",
        )
        guide = {int(k): v for k, v in read_archive("s907-guide-dates.json.gz", DATES_SHA)["repaired"].items()}
        report["changed_guide_dates"] = sum(dates_int[i] != guide[i] for i in dates_int)
        report["max_guide_displacement"] = max(abs(dates_int[i] - guide[i]) for i in dates_int)
        dates = {str(i): tick for i, tick in dates_int.items()}
        dates_data = json.dumps(dates, sort_keys=True).encode()
        with (args.export / "dates.json").open("xb") as f:
            f.write(dates_data)
        report["dates_sha256"] = sha256(dates_data).hexdigest()
    with (args.export / "report.json").open("x") as f:
        f.write(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        subprocess.run(
            [
                sys.executable,
                str(HERE / "s907_compact_extend.py"),
                str(args.export / "dates.json"),
                "--out",
                str(args.export / "extension"),
                "--dates-sha256",
                report["dates_sha256"],
                "--dtime",
                str(args.dtime),
            ],
            check=True,
        )


if __name__ == "__main__":
    main()
