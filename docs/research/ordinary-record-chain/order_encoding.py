"""Solve fixed physical targets with sparse Boolean issue-window thresholds."""

import argparse
from collections import Counter, defaultdict
from dataclasses import replace
import json
from pathlib import Path

from ortools.sat.python import cp_model

from open_fixed_layout import physical_graph
from problem import SCRATCH_SIZE, SLOT_LIMITS
from scripts.research.constant_issue_repair import checked_ops, instruction_digest
from scripts.research.shadow_scratch import _logical_operands
from scripts.reschedule_kernel import emit
from solver.memory_contract import MemoryContract, run_and_check
from verify_endpoint_windows import check


def build(graph, windows, horizon, capacities):
    model = cp_model.CpModel()
    lo = [windows[op.index][0] for op in graph.ops]
    hi = [horizon - 1 - windows[op.index][1] for op in graph.ops]
    if any(start > end for start, end in zip(lo, hi, strict=True)):
        raise ValueError("the proved issue windows do not fit this horizon")

    # Each literal says this issue has happened at or before the named tick.
    # No variable is required outside the window or at the known upper end.
    prefixes = [
        [model.new_bool_var(f"issued_{i}_by_{tick}") for tick in range(start, end)]
        for i, (start, end) in enumerate(zip(lo, hi, strict=True))
    ]

    def issued(i, tick):
        if tick < lo[i]:
            return False
        if tick >= hi[i]:
            return True
        return prefixes[i][tick - lo[i]]

    service = defaultdict(list)
    fixed = Counter()
    for op in graph.ops:
        i = op.index
        for earlier, later in zip(prefixes[i], prefixes[i][1:]):
            model.add_implication(earlier, later)
        for tick in range(lo[i], hi[i] + 1):
            key = (op.engine, tick)
            after, before = issued(i, tick), issued(i, tick - 1)
            if after is True:
                fixed[key] += 1
            else:
                service[key].append(after)
            if before is not False:
                service[key].append(-before)
    for key in sorted(set(service) | set(fixed)):
        model.add(sum(service[key]) + fixed[key] <= capacities[key[0]])

    # If the successor is issued by t, the predecessor is issued by t-lag.
    # Outside the indicated range the implication is already true.
    for (before, after), lag in graph.edges.items():
        for tick in range(lo[after], min(hi[after], hi[before] + lag - 1) + 1):
            left, right = issued(after, tick), issued(before, tick - lag)
            if left is True:
                model.add(right == 1)
            elif right is False:
                model.add(left == 0)
            else:
                model.add_implication(left, right)
    return model, prefixes, hi


def replay_dates(source, graph, dates, horizon, out):
    assert all(dates[b] >= dates[a] + lag for (a, b), lag in graph.edges.items())
    assert max(dates) < horizon
    retimed = sorted((replace(op, cycle=dates[op.index]) for op in graph.ops), key=lambda op: (op.cycle, op.index))
    assert _logical_operands(retimed, SCRATCH_SIZE) == _logical_operands(graph.ops, SCRATCH_SIZE)
    tape = source | {"instrs": emit(graph, dates, set())}
    checked_ops(tape)
    shape = {k: source[k] for k in ("forest_height", "batch_size", "rounds")}
    replay = run_and_check(tape["instrs"], MemoryContract.from_record(tape), shape=shape)
    if not replay["ok"]:
        raise ValueError(replay["violations"])
    (out / f"h{horizon}.json").write_text(json.dumps(tape) + "\n")
    return dict(
        cycles=max(dates) + 1,
        replays=len(replay["samples"]),
        code_sha256=instruction_digest(tape["instrs"]),
    )


def run(source, horizons, out, budget):
    graph = physical_graph(source)
    proof, windows = check(source, include_windows=True)
    out.mkdir(exist_ok=False)
    print(json.dumps({"source_window_proof": proof, "issues": graph.n, "edges": len(graph.edges)}), flush=True)
    for horizon in horizons:
        model, prefixes, hi = build(graph, windows, horizon, SLOT_LIMITS)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.max_deterministic_time = budget
        status = solver.solve(model)
        report = {
            "horizon": horizon,
            "status": solver.status_name(status),
            "deterministic_time": solver.response_proto.deterministic_time,
            "branches": solver.num_branches,
            "conflicts": solver.num_conflicts,
            "thresholds": len(model.proto.variables),
            "rows": len(model.proto.constraints),
        }
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            dates = [
                next((windows[i][0] + offset for offset, bit in enumerate(row) if solver.boolean_value(bit)), hi[i])
                for i, row in enumerate(prefixes)
            ]
            report.update(replay_dates(source, graph, dates, horizon, out))
        print(json.dumps(report), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("horizons", nargs="+", type=int)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--budget", type=float, default=2)
    args = parser.parse_args()
    run(json.loads(args.tape.read_bytes()), args.horizons, args.out, args.budget)


if __name__ == "__main__":
    main()
