"""Try target horizons for one independently priced fixed physical layout."""

import argparse
from dataclasses import replace
import json
from pathlib import Path

from ortools.sat.python import cp_model

from cpsat_lab import UnitAlternative, build_unit_alternatives
from endpoint_layout_floor import certify
from open_fixed_layout import physical_graph
from problem import SCRATCH_SIZE, SLOT_LIMITS
from scripts.research.constant_issue_repair import checked_ops, instruction_digest
from scripts.research.shadow_scratch import _logical_operands
from scripts.reschedule_kernel import emit
from solver.memory_contract import MemoryContract, run_and_check


def run(source, horizons, out, budget):
    graph = physical_graph(source)
    recipe = UnitAlternative(
        tuple(op.engine for op in graph.ops),
        tuple((a, b, lag) for (a, b), lag in graph.edges.items()),
        tuple(op.cycle for op in graph.ops),
    )
    proof, proved_windows = certify(graph, SLOT_LIMITS, instruction_digest(source["instrs"]), include_windows=True)
    out.mkdir(exist_ok=False)
    print(json.dumps({"resource_window_proof": proof}), flush=True)
    for horizon in horizons:
        model = build_unit_alternatives([recipe], SLOT_LIMITS)
        model.model.clear_hints()
        model.model.add(model.end <= horizon)
        model.model.add(model.end >= proof["floor"])
        for i, clock in enumerate(model.starts[0]):
            earliest, trailing = proved_windows[i]
            model.model.add(clock >= earliest)
            model.model.add(model.end >= clock + trailing + 1)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.max_deterministic_time = budget
        status = solver.solve(model.model)
        receipt = {
            "horizon": horizon,
            "status": solver.status_name(status),
            "bound": solver.best_objective_bound,
            "deterministic_time": solver.response_proto.deterministic_time,
            "branches": solver.num_branches,
        }
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            dates = [solver.value(clock) for clock in model.starts[0]]
            assert all(dates[b] >= dates[a] + lag for (a, b), lag in graph.edges.items())
            retimed = sorted(
                (replace(op, cycle=dates[op.index]) for op in graph.ops), key=lambda op: (op.cycle, op.index)
            )
            assert _logical_operands(retimed, SCRATCH_SIZE) == _logical_operands(graph.ops, SCRATCH_SIZE)
            tape = source | {"instrs": emit(graph, dates, set())}
            checked_ops(tape)
            dimensions = {k: source[k] for k in ("forest_height", "batch_size", "rounds")}
            replay = run_and_check(tape["instrs"], MemoryContract.from_record(tape), shape=dimensions)
            if not replay["ok"]:
                raise ValueError(replay["violations"])
            (out / f"h{horizon}.json").write_text(json.dumps(tape) + "\n")
            receipt.update(
                cycles=solver.value(model.end),
                physical_replays=len(replay["samples"]),
                code_sha256=instruction_digest(tape["instrs"]),
            )
        print(json.dumps(receipt), flush=True)
        if "cycles" in receipt:
            break


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("input", type=Path)
    p.add_argument("horizons", nargs="+", type=int)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--budget", type=float, default=2)
    args = p.parse_args()
    run(json.loads(args.input.read_bytes()), args.horizons, args.out, args.budget)


if __name__ == "__main__":
    main()
