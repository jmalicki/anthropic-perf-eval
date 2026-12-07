"""Schedule one of several already placed, straight-line physical layouts."""

import argparse
from dataclasses import replace
import json
from pathlib import Path

from ortools.sat.python import cp_model

from cpsat_lab import UnitAlternative, build_unit_alternatives

from problem import SCRATCH_SIZE, SLOT_LIMITS
from scripts.kernel_lift import Graph, scratch_edges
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


def solve(
    tapes,
    forced,
    budget,
    *,
    presolve=True,
    separate_blocks=False,
    precedence_domains=True,
    weak_floor=False,
    endpoint_floors=False,
):
    shape = ("forest_height", "batch_size", "rounds", "values_only")
    contexts = {
        (tuple(tape[key] for key in shape), json.dumps(MemoryContract.from_record(tape).to_json(), sort_keys=True))
        for tape in tapes
    }
    if len(contexts) != 1:
        raise ValueError("all arms must use the same benchmark shape and output contract")
    graphs = [physical_graph(tape) for tape in tapes]
    task_graphs = [
        UnitAlternative(
            tuple(op.engine for op in graph.ops),
            tuple((before, after, lag) for (before, after), lag in graph.edges.items()),
            tuple(op.cycle for op in graph.ops),
        )
        for graph in graphs
    ]
    placement = build_unit_alternatives(
        task_graphs,
        SLOT_LIMITS,
        forced=forced,
        separate_blocks=separate_blocks,
        precedence_domains=precedence_domains,
    )

    if weak_floor:
        placement.model.proto.variables[placement.end.index].domain[0] = 1

    endpoint = None
    if endpoint_floors:
        from endpoint_layout_floor import certify

        endpoint = [
            certify(graph, SLOT_LIMITS, instruction_digest(tape["instrs"]))
            for graph, tape in zip(graphs, tapes, strict=True)
        ]
        # Every schedule selects exactly one arm. Proofs derive all the dates
        # from that arm's fixed graph; they add no assumptions on its clocks.
        for literal, proof in zip(placement.selected, endpoint, strict=True):
            placement.model.add(placement.end >= proof["floor"]).only_enforce_if(literal)
        common_floor = min(proof["floor"] for proof in endpoint)
        placement.model.add(placement.end >= common_floor)

    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    solver.parameters.cp_model_presolve = presolve
    status = solver.solve(placement.model)
    receipt = {
        "status": solver.status_name(status),
        "deterministic_time": solver.response_proto.deterministic_time,
        "bound": solver.best_objective_bound,
        "branches": solver.num_branches,
        "inputs": [instruction_digest(tape["instrs"]) for tape in tapes],
        "forced": forced,
        "presolve": presolve,
        "separate_blocks": separate_blocks,
        "precedence_domains": precedence_domains,
        "common_path_floor": placement.common_floor,
        "objective_domain_lower": 1 if weak_floor else placement.common_floor,
        "witness_horizon": placement.horizon,
    }
    if endpoint is not None:
        receipt["endpoint_floors"] = endpoint
        receipt["common_endpoint_floor"] = common_floor
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None, receipt
    selected = [i for i, option in enumerate(placement.selected) if solver.boolean_value(option)]
    assert len(selected) == 1
    i = selected[0]
    graph = graphs[i]
    dates = [solver.value(clock) for clock in placement.starts[i]]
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
    parser.add_argument("--precedence-domains", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--open-only", action="store_true")
    parser.add_argument("--weak-floor", action="store_true", help="use only the trivial initial objective lower bound")
    parser.add_argument(
        "--endpoint-floors", action="store_true", help="derive resource-aware floors from both complete graphs"
    )
    args = parser.parse_args()
    tapes = [json.loads(path.read_bytes()) for path in args.inputs]
    args.out.mkdir(exist_ok=False)
    arms = [] if args.open_only else [(f"fixed-{i}", i) for i in range(len(tapes))]
    for label, pin in [*arms, ("open", None)]:
        tape, report = solve(
            tapes,
            pin,
            args.budget,
            presolve=args.presolve,
            separate_blocks=args.separate_blocks,
            precedence_domains=args.precedence_domains,
            weak_floor=args.weak_floor,
            endpoint_floors=args.endpoint_floors,
        )
        if tape is not None:
            (args.out / f"{label}.json").write_text(json.dumps(tape) + "\n")
        print(json.dumps({"arm": label} | report), flush=True)


if __name__ == "__main__":
    main()
