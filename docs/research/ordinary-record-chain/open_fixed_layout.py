"""Schedule one of several already placed, straight-line physical layouts."""

import argparse
from collections import defaultdict
from dataclasses import replace
import json
from pathlib import Path

from ortools.sat.python import cp_model

from problem import SCRATCH_SIZE, SLOT_LIMITS
from scripts.kernel_lift import Graph, asap, condense, heights, scratch_edges
from scripts.research.constant_issue_repair import checked_layouts, checked_ops, instruction_digest
from scripts.research.finite_word_memory_edges import memory_edges
from scripts.research.retime_scratch import memory_chronology
from scripts.research.shadow_scratch import _logical_operands
from scripts.reschedule_kernel import emit
from solver.memory_contract import MemoryContract
from verification.packet_layout_frame import validate_straight_line_tape


def physical_graph(tape):
    validate_straight_line_tape(tape["instrs"])
    ops = checked_ops(tape)
    layouts = checked_layouts(tape)
    for layout in layouts:
        memory_edges(ops, layout)
    order = memory_chronology(ops)
    edges, raw = scratch_edges(ops)
    for edge, lag in order.items():
        edges[edge] = max(edges.get(edge, 0), lag)
    return Graph(ops, edges, len(order), raw, order, layouts[0])


def solve(tapes, forced, budget, *, presolve=True, separate_blocks=False):
    shape = ("forest_height", "batch_size", "rounds", "values_only")
    contexts = {
        (tuple(tape[key] for key in shape), json.dumps(MemoryContract.from_record(tape).to_json(), sort_keys=True))
        for tape in tapes
    }
    if len(contexts) != 1:
        raise ValueError("all arms must use the same benchmark shape and output contract")
    graphs = [physical_graph(tape) for tape in tapes]
    horizon = max(max(op.cycle for op in graph.ops) + 1 for graph in graphs)
    model = cp_model.CpModel()
    active = [model.new_bool_var(f"layout-{i}") for i in range(len(graphs))]
    model.add_exactly_one(active)
    if forced is not None:
        model.add(active[forced] == 1)
    end = model.new_int_var(1, horizon, "end")
    model.minimize(end)
    clocks, intervals = [], defaultdict(list)
    hint = (
        forced if forced is not None else min(range(len(graphs)), key=lambda i: max(op.cycle for op in graphs[i].ops))
    )
    for i, (literal, graph) in enumerate(zip(active, graphs, strict=True)):
        components = condense(graph)
        heads, tails = asap(graph, components), heights(graph, components)
        if separate_blocks:
            # Each input calendar witnesses its private block at this horizon.
            # Only the selected block must finish by the common objective.
            ends = model.new_int_var(max(h + t for h, t in zip(heads, tails, strict=True)), horizon, f"end-{i}")
            model.add(ends <= end).only_enforce_if(literal)
            model.add_hint(ends, max(op.cycle for op in graph.ops) + 1)
        starts = [
            model.new_int_var_from_domain(
                cp_model.Domain.from_intervals(
                    [[head, horizon - tail]] if separate_blocks else [[0, 0], [head, horizon - tail]]
                ),
                f"t{i}-{j}",
            )
            for j, (head, tail) in enumerate(zip(heads, tails, strict=True))
        ]
        clocks.append(starts)
        model.add_hint(literal, int(i == hint))
        local_intervals = defaultdict(list) if separate_blocks else intervals
        for op, start in zip(graph.ops, starts, strict=True):
            j = op.index
            if separate_blocks:
                model.add(start + tails[j] <= ends)
                task = model.new_fixed_size_interval_var(start, 1, "issue")
            else:
                if heads[j]:
                    model.add(start >= heads[j]).only_enforce_if(literal)
                model.add(start + tails[j] <= end).only_enforce_if(literal)
                model.add(start == 0).only_enforce_if(~literal)
                task = model.new_optional_fixed_size_interval_var(start, 1, literal, "issue")
            model.add_hint(start, op.cycle if separate_blocks or i == hint else 0)
            local_intervals[op.engine].append(task)
        for (before, after), lag in graph.edges.items():
            edge = model.add(starts[after] >= starts[before] + lag)
            if not separate_blocks:
                edge.only_enforce_if(literal)
        if separate_blocks:
            for engine, tasks in local_intervals.items():
                model.add_cumulative(tasks, [1] * len(tasks), SLOT_LIMITS[engine])
    model.add_hint(end, max(op.cycle for op in graphs[hint].ops) + 1)
    for engine, tasks in intervals.items():
        model.add_cumulative(tasks, [1] * len(tasks), SLOT_LIMITS[engine])

    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    solver.parameters.cp_model_presolve = presolve
    status = solver.solve(model)
    receipt = {
        "status": solver.status_name(status),
        "deterministic_time": solver.response_proto.deterministic_time,
        "bound": solver.best_objective_bound,
        "inputs": [instruction_digest(tape["instrs"]) for tape in tapes],
        "forced": forced,
        "presolve": presolve,
        "separate_blocks": separate_blocks,
    }
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None, receipt
    selected = [i for i, option in enumerate(active) if solver.boolean_value(option)]
    assert len(selected) == 1
    i = selected[0]
    graph = graphs[i]
    dates = [solver.value(clock) for clock in clocks[i]]
    assert all(dates[b] >= dates[a] + lag for (a, b), lag in graph.edges.items())
    scheduled = sorted((replace(op, cycle=dates[op.index]) for op in graph.ops), key=lambda op: (op.cycle, op.index))
    assert _logical_operands(scheduled, SCRATCH_SIZE) == _logical_operands(graph.ops, SCRATCH_SIZE)
    code = emit(graph, dates, set())
    checked_ops({"instrs": code})
    return tapes[i] | {"instrs": code}, receipt | {
        "selected": i,
        "objective": int(solver.objective_value),
        "cycles": sum(map(bool, code)),
        "code_sha256": instruction_digest(code),
        "issues": len(graph.ops),
        "edges": len(graph.edges),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path, nargs="+")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--budget", type=float, default=2)
    parser.add_argument("--presolve", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--separate-blocks", action="store_true")
    args = parser.parse_args()
    tapes = [json.loads(path.read_bytes()) for path in args.inputs]
    args.out.mkdir(exist_ok=False)
    arms = [(f"fixed-{i}", i) for i in range(len(tapes))]
    for label, pin in [*arms, ("open", None)]:
        tape, report = solve(tapes, pin, args.budget, presolve=args.presolve, separate_blocks=args.separate_blocks)
        if tape is not None:
            (args.out / f"{label}.json").write_text(json.dumps(tape) + "\n")
        print(json.dumps({"arm": label} | report), flush=True)


if __name__ == "__main__":
    main()
