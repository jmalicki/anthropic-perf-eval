"""Compare native terminal two-hop packets with gathers and linear records."""

import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path

from scripts.memory_contract_report import report as memory_frame_report
from scripts.research.greedy_neighbourhood import build_one


def configuration(height, rounds, variant):
    plan = {
        "format": "emission-plan/1",
        "forest_height": height,
        "rounds": rounds,
        "groups": 32,
        "access": ["bits", "bits-flow", "bits-flow", *(["gather"] * (rounds - 3))],
    }
    records = []
    strided_selects = []
    if variant != "gather":
        for depth, offset in ((3, 0), (5, 24), (7, 120)):
            if variant == "linear" and depth + 1 == rounds:
                continue  # Plain records require a visit to the child level.
            record = {"depth": depth, "offset": offset, "fields": [2, 0, 1], "lease_values": True}
            if variant == "two-hop":
                record.update(offset=0, terminal_two_hop=True)
            records.append(record)
            if depth + 1 < rounds:
                strided_selects.extend([depth + 1, group, 2] for group in range(32))
    options = {
        "use_greedy": True,
        "values_only": True,
        "execution_contract": "graded",
        "merge_hash_stages": True,
        "index_form": "mirrored",
        "select_bit_source": "path",
        "raw_root_groups": 32,
        "greedy_barriers": "none",
        "greedy_priority": "wavefront",
        "greedy_shift_policy": "reserve",
        "greedy_split_shift": True,
        "greedy_justify": 10,
        "greedy_groups_in_flight": 32,
        "greedy_stagger_cycles": 9,
        "transform": [
            "coalesce-loads",
            "pure-cse",
            "vector-constants",
            "hash-tail-fold",
            "header-read",
            "late-pure-cse",
        ],
        "packet_records": records,
        "packet_strided_selects": strided_selects,
    }
    return plan, options


def retime_fixed(tape, budget):
    """Fixed physical graph with synchronous binary VALU shifts and unit issues."""
    from ortools.sat.python import cp_model

    from scripts.kernel_lift import CAP, NON_SHIFTABLE, asap, condense, heights
    from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape
    from scripts.research.retiming_price_certificate import issue_resources
    from scripts.reschedule_kernel import capacity_window_floor
    from verification.memory_alias import MemLayout

    frozen = MemLayout.from_metadata(tape, require_complete=True)
    if "n_nodes" in tape and (type(tape["n_nodes"]) is not int or tape["n_nodes"] != frozen.n_nodes):
        raise ValueError("n_nodes must agree with forest_height")
    extended = ExtendedHeader(frozen.forest_height, frozen.batch_size, frozen.rounds)
    graph = lift_tape(tape["instrs"], [frozen, extended])
    groups = condense(graph)
    head, tail = asap(graph, groups), heights(graph, groups)
    latest = max(op.cycle for op in graph.ops) + 1
    shiftable = {op.index for op in graph.ops if op.engine == "valu" and op.slot[0] not in NON_SHIFTABLE}
    window = capacity_window_floor(graph, head, tail, shiftable)
    per_op, caps = issue_resources(((op.engine, op.slot) for op in graph.ops), CAP, True)
    work = Counter()
    for demand in per_op:
        work.update(demand)
    resource_floor = {name: (work[name] + width - 1) // width for name, width in caps.items()}
    precedence = max(head) + 1
    floor = max(precedence, window["bound"] if window else 0, *resource_floor.values())

    model = cp_model.CpModel()
    finish = model.new_int_var(floor, latest, "makespan")
    starts, intervals, group_work = [], [], []
    for members in groups.members:
        first = members[0]
        start = model.new_int_var(head[first], latest - tail[first], "")
        starts.append(start)
        intervals.append(model.new_fixed_size_interval_var(start, 1, ""))
        model.add(start + tail[first] <= finish)
        model.add_hint(start, graph.ops[first].cycle)
        demand = Counter()
        for i in members:
            demand.update(per_op[i])
        group_work.append(demand)
    for child, parents in enumerate(groups.preds):
        for parent, lag in parents:
            model.add(starts[child] >= starts[parent] + lag)
    for name, cap in caps.items():
        selected = [(interval, use[name]) for interval, use in zip(intervals, group_work, strict=True) if use[name]]
        if selected:
            tasks, sizes = zip(*selected, strict=True)
            model.add_cumulative(tasks, sizes, cap)
    model.add_hint(finish, latest)
    model.minimize(finish)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    if status in (cp_model.INFEASIBLE, cp_model.MODEL_INVALID):
        raise ValueError(f"retiming model rejected the known source calendar: {solver.status_name(status)}")
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        times = [solver.value(starts[group]) for group in groups.group]
        if any(times[a] + lag > times[b] for (a, b), lag in graph.edges.items()):
            raise ValueError("fixed-tape witness violates precedence")
        usage = defaultdict(Counter)
        for tick, demand in zip(times, per_op, strict=True):
            usage[tick].update(demand)
        if any(count > caps[e] for tick in usage.values() for e, count in tick.items()):
            raise ValueError("fixed-tape witness exceeds synchronous issue capacity")
        latest = max(times) + 1
    lower = max(floor, round(solver.best_objective_bound))
    return {
        "precedence_floor": precedence,
        "resource_floors": resource_floor,
        "window_floor": window,
        "status": solver.status_name(status),
        "lower": lower,
        "upper": latest,
        "deterministic_time": solver.response_proto.deterministic_time,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--out", type=Path, help="new directory for the native build comparison")
    modes.add_argument("--retime", type=Path, nargs="+", help="fixed physical tapes to retime")
    parser.add_argument("--deterministic-time", type=float, default=2.0, help="retiming solve budget per tape")
    parser.add_argument("--height", type=int, default=8)
    parser.add_argument("--rounds", type=int, nargs="+", choices=(8, 9), default=(8, 9))
    args = parser.parse_args()
    if args.retime:
        if not math.isfinite(args.deterministic_time) or args.deterministic_time <= 0:
            parser.error("retiming budget must be finite and positive")
        for path in args.retime:
            result = retime_fixed(json.loads(path.read_bytes()), args.deterministic_time)
            print(json.dumps({"kernel": str(path), "budget": args.deterministic_time, **result}), flush=True)
        return 0
    args.out.mkdir(parents=True)
    successful = True
    for rounds in args.rounds:
        for variant in ("gather", "linear", "two-hop"):
            plan, options = configuration(args.height, rounds, variant)
            row = build_one(plan, options, rounds, args.out, f"r{rounds}-{variant}", None)
            instructions = row.pop("instrs", None)
            row.pop("build_s", None)
            row.pop("options", None)
            if instructions is not None:
                row["issues"] = dict(
                    Counter(engine for bundle in instructions for engine, slots in bundle.items() for _ in slots)
                )
                row["frames_preserved"] = memory_frame_report(
                    Path(row["kernel"]), spec="frame-preserving", layouts="all"
                )["ok"]
            print(json.dumps({"rounds": rounds, "variant": variant, **row}), flush=True)
            successful &= bool(row.get("proved") and row.get("passed") and row.get("frames_preserved"))
    return 0 if successful else 1


if __name__ == "__main__":
    raise SystemExit(main())
