"""Select equivalent scalar issue forms jointly within a bounded physical calendar."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path

from ortools.sat.python import cp_model

from problem import SCRATCH_SIZE
from scripts.kernel_lift import CAP
from scripts.research.affine_select_repack import issue, layouts, phased_slots, read_json, verify_same_memory
from scripts.research.constant_issue_repair import MASK, checked_ops, common_literal, instruction_digest
from scripts.research.core_guided_retiming import lift_tape
from scripts.research.solver_budget import budget_stop
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms

DEFAULT_RADIUS = 1
DEFAULT_BLOCK_SIZE = 64
DEFAULT_PROOF_SLOTS = 200_000


class ScalarIssueTerms(AliasTerms):
    def binop(self, op, a, b):
        # Hardware add_imm performs word arithmetic, including x - c = x + (-c).
        if op == "-" and (literal := self.const_value(b)) is not None:
            return super().binop("+", a, self.const(-literal))
        return super().binop(op, a, b)


def offer_forms(ops, header_layouts):
    states = []
    for layout in header_layouts:
        terms = AliasTerms()
        states.append((terms, _WrittenMemory(terms, layout.header()), [terms.const(0)] * SCRATCH_SIZE))

    forms = [[(op.engine, op.slot)] for op in ops]
    for _, bundle in phased_slots(ops, [op.cycle for op in ops]):
        scalar = []
        for op in bundle:
            kind, dest, *args = op.slot
            if op.engine == "alu" and kind in ("+", "-"):
                left, right = args
                literal = common_literal(states, right)
                if literal is not None:
                    immediate = literal if kind == "+" else -literal
                    forms[op.index].append(("flow", ["add_imm", dest, left, immediate & MASK]))
                elif kind == "+" and (literal := common_literal(states, left)) is not None:
                    forms[op.index].append(("flow", ["add_imm", dest, right, literal]))
            if op.engine == "alu" or (op.engine == "flow" and kind == "add_imm"):
                scalar.append(op)
        for state in states:
            issue(*state, bundle)
        for op in scalar:
            dest = op.slot[1]
            literal = common_literal(states, dest)
            if literal is not None:
                forms[op.index].append(("load", ["const", dest, literal]))
    return forms


def solve_block(graph, indices, edges, forms, times, occupied, radius, budget, backstop):
    jobs = {index for index in indices if graph.ops[index].engine in ("flow", "load") or len(forms[index]) > 1}
    if not any(graph.ops[index].engine == "alu" and len(forms[index]) > 1 for index in jobs):
        return {}, None

    model = cp_model.CpModel()
    rows = defaultdict(list)
    fixed = Counter((times[i], graph.ops[i].engine) for i in indices if i not in jobs)
    lower = {i: max(min(occupied), times[i] - radius) for i in jobs}
    upper = {i: min(max(occupied), times[i] + radius) for i in jobs}
    # The current calendar is feasible. Use committed neighboring blocks to trim
    # boundary domains, while retaining every edge within this block.
    for a, b, lag in edges:
        if a not in jobs and b in jobs:
            lower[b] = max(lower[b], times[a] + lag)
        if a in jobs and b not in jobs:
            upper[a] = min(upper[a], times[b] - lag)

    choices, timing, costs = {}, {}, []
    weight = 2 * len(jobs) + 1
    for i in sorted(jobs):
        choices[i] = options = []
        original = times[i]
        for tick in range(lower[i], upper[i] + 1):
            if tick not in occupied:
                continue
            for form, (engine, _) in enumerate(forms[i]):
                flag = model.new_bool_var("")
                rows[tick, engine].append(flag)
                model.add_hint(flag, int(tick == original and form == 0))
                options.append((flag, tick, form))
                saving = int(graph.ops[i].engine == "alu" and form != 0)
                cost = weight * saving - int(form != 0) - int(tick != original)
                if cost:
                    costs.append(cost * flag)
        model.add_exactly_one(flag for flag, _, _ in options)
        timing[i] = model.new_int_var(lower[i], upper[i], "")
        model.add(timing[i] == sum(tick * flag for flag, tick, _ in options))
        model.add_hint(timing[i], original)
    for a, b, lag in edges:
        if a in jobs and b in jobs and upper[a] + lag > lower[b]:
            model.add(timing[a] + lag <= timing[b])
    for (tick, engine), row in rows.items():
        model.add(sum(row) <= CAP[engine] - fixed[tick, engine])
    model.maximize(sum(costs))

    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = budget
    solver.parameters.max_time_in_seconds = backstop
    result = solver.solve(model)
    status = solver.status_name(result)
    used = solver.response_proto.deterministic_time
    stop = budget_stop(status, used, budget, solver.response_proto.wall_time, backstop)
    accepted = (
        stop in ("proof", "dtime") and result in (cp_model.OPTIMAL, cp_model.FEASIBLE) and solver.objective_value > 0
    )
    log = {
        "status": status,
        "dtime_used": used,
        "stopped_on": stop,
        "accepted": accepted,
        "complete": stop in ("proof", "dtime"),
        "objective_bound": solver.best_objective_bound,
    }
    if not accepted:
        return {}, log
    selected = {
        i: (tick, form)
        for i, row in choices.items()
        for flag, tick, form in row
        if solver.value(flag) and (form != 0 or tick != times[i])
    }
    return selected, log


def select(
    tape,
    deterministic_time,
    *,
    radius=DEFAULT_RADIUS,
    block_size=DEFAULT_BLOCK_SIZE,
    proof_slots=DEFAULT_PROOF_SLOTS,
    backstop=300.0,
):
    """Spend deterministic time per eligible block and replay before accepting an edit."""
    if not math.isfinite(deterministic_time) or deterministic_time <= 0:
        raise ValueError("deterministic budget must be finite and positive")
    if radius < 0 or block_size <= 0 or proof_slots < 0:
        raise ValueError("expected nonnegative radius and proof slots and a positive block size")
    if not math.isfinite(backstop) or backstop <= 0:
        raise ValueError("wall-clock backstop must be finite and positive")
    code = tape["instrs"]
    report = {
        "blocks": [],
        "moves": {},
        "verified": False,
        "cycles": sum(any(b.values()) for b in code),
        "deterministic_time": 0.0,
        "status": "unchanged",
    }
    if (
        tape.get("relaxed_scratch")
        or not any(any(bundle.values()) for bundle in code)
        or any(slots and engine not in CAP for b in code for engine, slots in b.items())
        or any(slot[0] not in ("add_imm", "select", "vselect") for b in code for slot in b.get("flow", ()))
    ):
        return tape, report | {"reason": "requires a nonempty straight-line tape at machine scratch size"}
    # Charge complete symbolic passes in issued slots: form discovery uses both
    # layouts, plus source and candidate replay under both layouts.
    if 6 * sum(len(slots) for b in code for slots in b.values()) > proof_slots:
        return tape, report | {"reason": "symbolic slot budget exhausted"}

    # Empty engine rows carry no instruction and some generator paths retain them.
    clean = [{engine: slots for engine, slots in bundle.items() if slots} for bundle in code]
    checked_ops(tape | {"instrs": clean})
    try:
        header_layouts = layouts(tape, require_complete=True)
        if tape.get("n_nodes", header_layouts[0].n_nodes) != header_layouts[0].n_nodes:
            raise ValueError("n_nodes must match the complete benchmark tree")
        graph = lift_tape(clean, list(header_layouts))
        forms = offer_forms(graph.ops, header_layouts)
    except ValueError as exc:
        return tape, report | {"reason": f"source proof unavailable: {exc}"}
    times = [op.cycle for op in graph.ops]
    selected = [0] * len(graph.ops)
    indices, edges, occupied = defaultdict(list), defaultdict(list), defaultdict(set)
    for op in graph.ops:
        block = op.cycle // block_size
        indices[block].append(op.index)
        occupied[block].add(op.cycle)
    for (a, b), lag in graph.edges.items():
        for block in {times[a] // block_size, times[b] // block_size}:
            edges[block].append((a, b, lag))

    for block, members in indices.items():
        edits, log = solve_block(
            graph, members, edges[block], forms, times, occupied[block], radius, deterministic_time, backstop
        )
        if log is not None:
            report["blocks"].append({"start": block * block_size, **log})
            report["deterministic_time"] += log["dtime_used"]
        for i, (tick, form) in edits.items():
            times[i], selected[i] = tick, form

    if not any(selected):
        return tape, report
    candidate = [defaultdict(list) for _ in code]
    moves = Counter()
    for op, tick, form in zip(graph.ops, times, selected, strict=True):
        engine, slot = forms[op.index][form]
        if form:
            moves[f"{op.engine} to {engine}"] += 1
        candidate[tick][engine].append(slot)
    output = tape | {"instrs": [dict(bundle) for bundle in candidate]}
    try:
        if any(times[a] + lag > times[b] for (a, b), lag in graph.edges.items()):
            raise ValueError("candidate violates a lifted dependency")
        ops = checked_ops(output)
        verify_same_memory(tape, ops, [op.cycle for op in ops], graph.ops, terms_type=ScalarIssueTerms)
    except ValueError as exc:
        return tape, report | {"reason": f"candidate proof failed: {exc}"}
    return output, report | {
        "status": "changed",
        "moves": dict(moves),
        "verified": True,
        "cycles": sum(bool(bundle) for bundle in candidate),
        "retimed": sum(op.cycle != tick for op, tick in zip(graph.ops, times, strict=True)),
        "sha256": instruction_digest(output["instrs"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--deterministic-time", type=float, required=True, help="budget per eligible block")
    parser.add_argument("--radius", type=int, default=DEFAULT_RADIUS)
    parser.add_argument("--block-size", type=int, default=DEFAULT_BLOCK_SIZE)
    parser.add_argument("--proof-slots", type=int, default=DEFAULT_PROOF_SLOTS)
    args = parser.parse_args()
    tape, report = select(
        read_json(args.source),
        args.deterministic_time,
        radius=args.radius,
        block_size=args.block_size,
        proof_slots=args.proof_slots,
    )
    with args.out.open("x") as stream:
        json.dump(tape, stream, separators=(",", ":"))
        stream.write("\n")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
