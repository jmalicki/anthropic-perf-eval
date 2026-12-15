"""Recover a Boolean VSELECT from arithmetic and exchange an incumbent scalar FLOW issue."""

import argparse
from collections import Counter, defaultdict
from itertools import islice, product
import json
from pathlib import Path

from problem import SCRATCH_SIZE, VLEN
from scripts.kernel_lift import CAP, scratch_edges
from scripts.research.affine_select_repack import (
    MASK,
    affine_add,
    affine_terms,
    flow_calendar,
    issue,
    new_operation,
    phased_slots,
    read_json,
)
from scripts.research.calendar_unit_fma import _removable
from scripts.research.constant_splat_calendar import operations, source_slots
from scripts.research.physical_operand_sharing import instruction_sha
from scripts.research.priced_port_materialization import checked_layouts, verified_rewrite
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms
from verification.packet_layout_frame import validate_straight_line_tape


def select_arms(terms, form, scratch, slot):
    name, destination, *inputs = slot
    for position in (0, 1):
        predicate = inputs[position]
        if not all(terms.is_bool(word) for word in scratch[predicate : predicate + VLEN]):
            continue
        arms = []
        for bit in (0, 1):
            target = []
            for lane in range(VLEN):
                operands = [scratch[base + lane] for base in inputs]
                operands[position] = terms.const(bit)
                if name == "multiply_add":
                    result = affine_add(form(operands[2]), form(operands[1 - position]), bit)
                else:
                    result = form(terms.binop(name, *operands))
                target.append(result)
            matches = (
                base
                for base in range(SCRATCH_SIZE - VLEN + 1)
                if all(form(scratch[base + j]) == wanted for j, wanted in enumerate(target))
            )
            arms.append(tuple(islice(matches, 4)))
        for yes, no in product(arms[1], arms[0]):
            yield "flow", ("vselect", destination, predicate, yes, no)


def scalar_offers(terms, scratch, slot):
    _, destination, source, immediate = slot
    constant = terms.const_value(scratch[source])
    if constant is not None:
        yield "load", ("const", destination, (constant + immediate) & MASK)
    for word, term in enumerate(scratch):
        if terms.const_value(term) == immediate & MASK:
            yield "alu", ("+", destination, source, word)
            break


def catalog(tape, ops):
    rows = phased_slots(ops, [op.cycle for op in ops])
    candidates = {}
    for index, layout in enumerate(checked_layouts(tape)):
        terms = AliasTerms()
        form = affine_terms(terms)
        memory = _WrittenMemory(terms, layout.header())
        scratch = [terms.const(0)] * SCRATCH_SIZE
        for _, row in rows:
            for op in row:
                if op.engine == "valu" and op.slot[0] in ("multiply_add", "*", "+", "-", "^"):
                    offers = select_arms(terms, form, scratch, op.slot)
                elif op.engine == "flow" and op.slot[0] == "add_imm":
                    offers = scalar_offers(terms, scratch, op.slot)
                else:
                    continue
                if index:
                    candidates[op.index].intersection_update(offers)
                else:
                    candidates[op.index] = set(offers)
            issue(terms, memory, scratch, row)
    return {i: sorted(offers) for i, offers in candidates.items() if offers}


def prune(ops):
    _, raw = scratch_edges(ops)
    inputs = defaultdict(set)
    for source, dest in raw:
        inputs[dest].add(source)
    live = set()
    for op in reversed(ops):
        if op.index in live or not _removable(op.engine, op.slot[0]):
            live.add(op.index)
            live.update(inputs[op.index])
    return [new_operation(i, op.cycle, op.engine, op.slot) for i, op in enumerate(op for op in ops if op.index in live)]


def arithmetic(ops):
    return sum(len(op.writes) for op in ops if op.engine in ("alu", "valu"))


def substituted(original, changes):
    """The pruned operations after applying `changes`, and the arithmetic lanes they save."""
    ops = prune(
        [new_operation(op.index, op.cycle, *changes[op.index]) if op.index in changes else op for op in original]
    )
    return ops, arithmetic(original) - arithmetic(ops)


def overflow(ops):
    """Non-FLOW issue rows over capacity at their fixed ticks: sorted (tick, engine, excess)."""
    occupied = Counter((op.cycle, op.engine) for op in ops if op.engine != "flow")
    return sorted((tick, engine, n - CAP[engine]) for (tick, engine), n in occupied.items() if n > CAP[engine])


def flow_times(tape, ops):
    """The exact FLOW calendar with every other issue held at its tick, or None."""
    edges, _ = scratch_edges(ops)
    predecessors = [{} for _ in ops]
    for (source, dest), lag in edges.items():
        predecessors[dest][source] = lag
    return flow_calendar(
        predecessors, [op.cycle for op in ops], {op.index for op in ops if op.engine == "flow"}, len(tape["instrs"])
    )


def packages(original, offers):
    """Every candidate substitution in discovery order: a VALU recovery, alone or with one FLOW peer."""
    scalars = [{i: choice} for i, choices in offers.items() if original[i].engine == "flow" for choice in choices]
    for i, choices in offers.items():
        if original[i].engine != "valu":
            continue
        for choice in choices:
            for peer in [{}, *scalars]:
                yield peer | {i: choice}


def blocked(tape):
    """Candidates that save lanes and fit the FLOW calendar but overflow another engine's fixed tick.

    Each overflowing row is a capacity requirement an earlier pass could meet by retiring an issue
    in that row. Returned in discovery order with the substitutions, lanes saved and overflow.
    """
    validate_straight_line_tape(tape["instrs"])
    original = operations(source_slots(tape))
    result = []
    for changes in packages(original, catalog(tape, original)):
        ops, saved = substituted(original, changes)
        rows = overflow(ops)
        if saved > 0 and rows and flow_times(tape, ops) is not None:
            result.append({"substitutions": changes, "saved": saved, "overflow": rows})
    return result


def repair(tape, original, changes):
    ops, saved = substituted(original, changes)
    if saved <= 0 or overflow(ops):
        return None
    times = flow_times(tape, ops)
    if times is None:
        return None
    bundles = [{} for _ in tape["instrs"]]
    for op, tick in zip(ops, times, strict=True):
        bundles[tick].setdefault(op.engine, []).append(op.slot)
    for tick, row in enumerate(bundles):
        if row and not tape["instrs"][tick]:
            return None
        if not row and tape["instrs"][tick]:
            row["alu"] = []
    try:
        result = verified_rewrite(tape, bundles, original)
    except ValueError:
        return None
    return result, saved


def discover(tape):
    validate_straight_line_tape(tape["instrs"])
    original = operations(source_slots(tape))
    tried = 0
    for changes in packages(original, catalog(tape, original)):
        tried += 1
        result = repair(tape, original, changes)
        if result:
            output, saved = result
            return output, {"attempts": tried, "removed_arithmetic_lanes": saved, "substitutions": changes}
    return tape, {"attempts": tried, "removed_arithmetic_lanes": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    source = read_json(args.source)
    result, report = discover(source)
    with args.out.open("x") as out:
        json.dump(result, out, separators=(",", ":"))
    print(json.dumps(report | {"source": instruction_sha(source), "result": instruction_sha(result)}, indent=2))


if __name__ == "__main__":
    main()
