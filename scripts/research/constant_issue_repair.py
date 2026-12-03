"""Recover a physical calendar using equivalent literal and arithmetic issue encodings."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path

from ortools.sat.python import cp_model

from problem import SCRATCH_SIZE, VLEN
from scripts.kernel_lift import CAP, NON_SHIFTABLE
from scripts.research.affine_select_repack import issue, layouts, new_operation, read_json, verify_same_memory
from scripts.research.core_guided_retiming import lift_tape
from scripts.research.frozen_region import straight_line_slot_effects
from scripts.research.scratch_version_layout import verify_versions
from solver.finite_jump_domains import validate_slot
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms

MASK = (1 << 32) - 1


def instruction_digest(code):
    # Physical op IDs follow the input engine iteration order within each bundle.
    return hashlib.sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest()


def checked_ops(tape):
    ops = []
    for tick, bundle in enumerate(tape["instrs"]):
        for engine, slots in bundle.items():
            if engine not in CAP or len(slots) > CAP[engine]:
                raise ValueError(f"invalid issue width at tick {tick}")
            for slot in slots:
                validate_slot(engine, tuple(slot))
                straight_line_slot_effects(engine, slot)
                ops.append(new_operation(len(ops), tick, engine, slot))
    return ops


def common_literal(states, word):
    left, right = (terms.const_value(scratch[word]) for terms, _, scratch in states)
    return left if left == right else None


def checked_layouts(tape):
    shape = layouts(tape, require_complete=True)
    nodes = tape.get("n_nodes", shape[0].n_nodes)
    if type(nodes) is not int or nodes != shape[0].n_nodes:
        raise ValueError("n_nodes must match the complete benchmark tree")
    return shape


def lift_source(tape):
    """Lift a checked tape and keep physical operation indices in bundle order."""
    source = checked_ops(tape)
    graph = lift_tape(tape["instrs"], list(checked_layouts(tape)))
    if any((a.cycle, a.engine, a.slot) != (b.cycle, b.engine, b.slot) for a, b in zip(source, graph.ops, strict=True)):
        raise ValueError("lift changed the order of source operations")
    return source, graph


def common_constants(states):
    """One live register for each scalar with the same proved value on both layouts."""
    known = {}
    for addr in range(SCRATCH_SIZE):
        value = common_literal(states, addr)
        if value is not None:
            known.setdefault(value, addr)
    return known


def alternatives(op, known, states):
    slots = [[(op.engine, op.slot)]]
    name, dest, *args = op.slot
    if op.engine == "valu" and name not in NON_SHIFTABLE:
        a, b = args
        slots.append([("alu", [name, dest + k, a + k, b + k]) for k in range(VLEN)])
    if known is None or name not in ("const", "add_imm"):
        return slots

    if name == "add_imm":
        base, immediate = args
        base_value = common_literal(states, base)
        if base_value is None:
            return slots
        value = (base_value + immediate) & MASK
    else:
        value = args[0] & MASK

    forms = {"load": ["const", dest, value]}
    if known:
        first, addr = next(iter(known.items()))
        forms["flow"] = ["add_imm", dest, addr, (value - first) & MASK]
    for x, a in known.items():
        for opcode, y in [("+", (value - x) & MASK), ("-", (x - value) & MASK), ("^", x ^ value)]:
            if y in known:
                forms["alu"] = [opcode, dest, a, known[y]]
                break
        if "alu" in forms:
            break
    slots.extend([[(engine, slot)] for engine, slot in forms.items() if engine != op.engine])
    return slots


class EncodingFailure(ValueError):
    """A valid calendar could not be encoded within the given solver budget."""

    def __init__(self, message, deterministic_time=0.0):
        super().__init__(message)
        self.deterministic_time = deterministic_time


def repair_tick(ops, states, budget):
    counts = Counter(op.engine for op in ops)
    original = [[(op.engine, op.slot)] for op in ops]
    if all(n <= CAP[e] for e, n in counts.items()):
        return original, 0.0
    if budget <= 0:
        raise EncodingFailure("fixed tick has no recovered encoding: deterministic budget exhausted")
    known = common_constants(states) if any(op.slot[0] in ("const", "add_imm") for op in ops) else None
    alts = [alternatives(op, known, states) for op in ops]
    model = cp_model.CpModel()
    flags = []
    usage = defaultdict(list)
    cost = []
    for op, choices in zip(ops, alts, strict=True):
        selected = [model.new_bool_var("") for _ in choices]
        flags.append(selected)
        model.add_exactly_one(selected)
        for index, (flag, slots) in enumerate(zip(selected, choices, strict=True)):
            for engine, count in Counter(e for e, _ in slots).items():
                usage[engine].append(count * flag)
            if index:
                cost.append((1 if op.engine == "valu" else 2) * flag)
    for engine, terms in usage.items():
        model.add(sum(terms) <= CAP[engine])
    model.minimize(sum(cost))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = budget
    result = solver.solve(model)
    if result not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        raise EncodingFailure(
            f"fixed tick has no recovered encoding: {solver.status_name(result)}",
            solver.response_proto.deterministic_time,
        )
    chosen = [
        choices[next(i for i, f in enumerate(row) if solver.value(f))] for choices, row in zip(alts, flags, strict=True)
    ]
    return chosen, solver.response_proto.deterministic_time


def recover(tape, times, deterministic_time=1.0):
    if not math.isfinite(deterministic_time) or deterministic_time <= 0:
        raise ValueError("per-tick deterministic budget must be finite and positive")
    source, graph = lift_source(tape)
    return recover_lifted(tape, times, source, graph, deterministic_time)


def recover_lifted(tape, times, source, graph, per_tick_budget, total_budget=math.inf):
    """Encode a calendar using the already checked source and its dual-layout lift."""
    if not source or len(times) != len(source) or any(type(t) is not int or t < 0 for t in times):
        raise ValueError("expected one nonnegative integer tick per source operation")
    if any(times[a] + lag > times[b] for (a, b), lag in graph.edges.items()):
        raise ValueError("seed violates source dependencies")
    groups = defaultdict(list)
    for op, tick in zip(source, times, strict=True):
        groups[tick].append(op)
    states = []
    for layout in checked_layouts(tape):
        terms = AliasTerms()
        states.append((terms, _WrittenMemory(terms, layout.header()), [terms.const(0)] * SCRATCH_SIZE))

    out = []
    moves = []
    total = 0.0
    for tick in range(max(times) + 1):
        ops = groups[tick]
        try:
            encodings, consumed = repair_tick(ops, states, min(per_tick_budget, total_budget - total))
        except EncodingFailure as failure:
            raise EncodingFailure(str(failure), total + failure.deterministic_time) from failure
        total += consumed
        bundle = defaultdict(list)
        emitted = []
        for op, slots in zip(ops, encodings, strict=True):
            changed = slots != [(op.engine, op.slot)]
            locations = []
            for engine, slot in slots:
                emitted.append(new_operation(len(emitted), tick, engine, slot))
                if changed:
                    locations.append({"engine": engine, "slot_index": len(bundle[engine])})
                bundle[engine].append(slot)
            if changed:
                # Record positions while emitting the slots. Address-range matching
                # is ambiguous for in-place arithmetic and overlapping operands.
                moves.append(
                    {
                        "tick": tick,
                        "operation": op.index,
                        "from": op.engine,
                        "to": slots[0][0],
                        "source_tick": op.cycle,
                        "source_slot": op.slot,
                        "output_slots": locations,
                    }
                )
        if any(len(slots) > CAP[e] for e, slots in bundle.items()):
            raise ValueError("emitted bundle exceeds issue capacity")
        for state in states:
            issue(*state, emitted)
        out.append(dict(bundle))
    result = tape | {"instrs": out}
    actual = checked_ops(result)
    verify_same_memory(tape, actual, [op.cycle for op in actual], source)
    report = {
        "cycles": sum(bool(bundle) for bundle in out),
        "scheduled_ticks": len(out),
        "moves": moves,
        "deterministic_time": total,
        "sha256": instruction_digest(out),
    }
    if "physical_postpass" in result and report["sha256"] != instruction_digest(tape["instrs"]):
        report["parent_physical_postpass"] = result.pop("physical_postpass")
    return result, report


def transfer_clock(donor, target, calendar):
    """Rebind a donor seed only when all physical issue positions and operand versions agree."""
    donor_code = donor["instrs"]
    target_code = target["instrs"]
    if calendar["source_sha256"] != instruction_digest(donor_code):
        raise ValueError("calendar digest differs from donor source")
    if checked_layouts(donor) != checked_layouts(target):
        raise ValueError("calendar transfer requires identical benchmark shapes")
    donor_ops = checked_ops(donor)
    checked_ops(target)
    times = calendar["times"]
    if len(times) != len(donor_ops) or any(type(t) is not int or t < 0 for t in times):
        raise ValueError("expected one nonnegative integer tick per donor operation")

    def canonical(code):
        return [{engine: bundle[engine] for engine in sorted(bundle)} for bundle in code]

    def coordinates(code):
        return [
            (tick, engine, i)
            for tick, bundle in enumerate(code)
            for engine, ops in bundle.items()
            for i in range(len(ops))
        ]

    reads = verify_versions(canonical(donor_code), canonical(target_code), SCRATCH_SIZE, SCRATCH_SIZE)
    clock_at = dict(zip(coordinates(donor_code), times, strict=True))
    rebound = [clock_at[coord] for coord in coordinates(target_code)]
    return rebound, {
        "donor_instruction_sha256": instruction_digest(donor_code),
        "target_instruction_sha256": instruction_digest(target_code),
        "verified_operand_versions": reads,
    }


def verify_reference(result, reference):
    if checked_layouts(result) != checked_layouts(reference):
        raise ValueError("reference and result must use identical benchmark shapes")
    ops = checked_ops(result)
    verify_same_memory(result, ops, [op.cycle for op in ops], checked_ops(reference))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("calendar", type=Path, help="physical operation times and ordered source digest")
    parser.add_argument(
        "--calendar-parent",
        type=Path,
        help="prove a donor clock transfer across a scratch allocation or engine-key ordering change",
    )
    parser.add_argument("--reference", type=Path, help="also prove memory equality against an earlier source tape")
    parser.add_argument("--deterministic-time", type=float, default=1.0, help="per overfull tick")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    source = read_json(args.source)
    plan = read_json(args.calendar)
    lineage = None
    if args.calendar_parent:
        times, lineage = transfer_clock(read_json(args.calendar_parent), source, plan)
    else:
        if plan["source_sha256"] != instruction_digest(source["instrs"]):
            parser.error("calendar digest differs from source")
        times = plan["times"]
    result, report = recover(source, times, args.deterministic_time)
    if lineage:
        report["warm_clock"] = lineage
    if args.reference:
        try:
            verify_reference(result, read_json(args.reference))
        except ValueError as failure:
            parser.error(str(failure))
    with args.out.open("x") as stream:
        stream.write(json.dumps(result, separators=(",", ":")) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
