"""Offer exact arithmetic encodings for physical VSELECTs and repair a FLOW-only calendar."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from functools import cache
import gzip
import hashlib
from heapq import heappop, heappush
import json
from pathlib import Path
from types import SimpleNamespace

from problem import SCRATCH_SIZE, VLEN
from scripts.inspect_schedule import slot_effects
from scripts.kernel_lift import CAP, NON_SHIFTABLE, KOp, condense, scratch_edges
from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape
from scripts.reschedule_kernel import _recover_shifted, emit
from verification.kernel_dataflow import _WrittenMemory, _execute
from verification.memory_alias import AliasTerms, MemLayout

MASK = (1 << 32) - 1
ZERO = (0, ())
ARITHMETIC = {"+", "-", "*", "^", "multiply_add"}


def layouts(tape, *, require_complete=False):
    frozen = MemLayout.from_metadata(tape, require_complete=require_complete)
    return frozen, ExtendedHeader(frozen.forest_height, frozen.batch_size, frozen.rounds)


def phased_slots(ops, times):
    bundles = defaultdict(list)
    for op, tick in zip(ops, times, strict=True):
        bundles[tick].append(op)
    return sorted(bundles.items())


def issue(terms, memory, scratch, slots):
    """Issue from a shared pre-cycle register state, then commit writes."""
    stores = []
    pending = {}
    for op in slots:
        if op.engine == "store":
            name, address, source = op.slot
            width = VLEN if name == "vstore" else 1
            stores.extend(
                (terms.store_lane_address(scratch[address], lane), scratch[source + lane]) for lane in range(width)
            )
        else:
            result = _execute(terms, scratch.__getitem__, op.engine, op.slot, memory.load)
            if result is not None:
                writes, values, _ = result
                if pending.keys() & set(writes):
                    raise ValueError("calendar has simultaneous scratch writes")
                pending.update(zip(writes, values, strict=True))
    for address, value in stores:
        memory.store(address, value)
    for address, value in pending.items():
        scratch[address] = value


def verify_same_memory(tape, ops, times, reference, *, terms_type=AliasTerms):
    """Require structural identity of all written memory under both benchmark headers."""
    for layout in layouts(tape):
        terms = terms_type()
        memories = []
        for rows in (phased_slots(reference, [op.cycle for op in reference]), phased_slots(ops, times)):
            memory = _WrittenMemory(terms, layout.header())
            scratch = [terms.const(0)] * SCRATCH_SIZE
            for _, slots in rows:
                issue(terms, memory, scratch, slots)
            memories.append(memory)
        original, candidate = memories
        if original.written != candidate.written or any(
            original.load(terms.const(addr)) != candidate.load(terms.const(addr)) for addr in original.written
        ):
            raise ValueError(f"final memory or write footprint differs under the {layout.forest_p}-word header")


def affine_add(left, right, scale=1):
    coefficients = Counter(dict(left[1]))
    for atom, weight in right[1]:
        coefficients[atom] += scale * weight
    return (
        (left[0] + scale * right[0]) & MASK,
        tuple(sorted((atom, weight & MASK) for atom, weight in coefficients.items() if weight & MASK)),
    )


def affine_terms(terms):
    """Canonical word-affine fragments, with every non-affine subterm an opaque atom."""

    @cache
    def form(t):
        expression = terms.defs[t]
        kind = expression[0]
        constant = terms.const_value(t)
        if constant is not None:
            return constant, ()
        if kind in ("+", "-"):
            left, right = (form(src) for src in expression[1:])
            return affine_add(left, right, 1 if kind == "+" else -1)
        if kind in ("*", "fma"):
            left, right = (form(src) for src in expression[1:3])
            if not left[1] or not right[1]:
                addend = form(expression[3]) if kind == "fma" else ZERO
                return affine_add(addend, right, left[0]) if not left[1] else affine_add(addend, left, right[0])
        if kind == "sel":
            condition, yes, no = expression[1:]
            base = form(no)
            delta = affine_add(form(yes), base, -1)
            if not delta[1] and terms.is_bool(condition):
                return affine_add(base, form(condition), delta[0])
        return 0, ((t, 1),)

    return form


def arithmetic_options(terms, form, scratch, slot):
    """Return vector recipes with complete currently available operands."""
    _, dest, pred, yes, no = slot
    if any(not terms.is_bool(value) for value in scratch[pred : pred + VLEN]):
        return set()
    left, right = scratch[yes : yes + VLEN], scratch[no : no + VLEN]
    deltas = [affine_add(form(a), form(b), -1) for a, b in zip(left, right, strict=True)]
    recipes = set()
    if all(delta == (1, ()) for delta in deltas):
        recipes.add(("+", dest, no, pred))
    if all(delta == (MASK, ()) for delta in deltas):
        recipes.add(("-", dest, no, pred))
    if all(form(value) == ZERO for value in right):
        recipes.add(("*", dest, pred, yes))
    if all(terms.binop("^", a, terms.const(1)) == b for a, b in zip(left, right, strict=True)):
        recipes.add(("^", dest, no, pred))
    if any(delta != ZERO for delta in deltas):
        for i, value in enumerate(scratch[: SCRATCH_SIZE - VLEN + 1]):
            if form(value) == deltas[0] and all(
                form(a) == b for a, b in zip(scratch[i : i + VLEN], deltas, strict=True)
            ):
                recipes.add(("multiply_add", dest, pred, i, no))
    return recipes


def select_catalog(tape, ops, times):
    """Intersect exact VSELECT alternatives derived under the two supported headers."""
    result = {}
    for layout_index, layout in enumerate(layouts(tape)):
        terms = AliasTerms()
        form = affine_terms(terms)
        memory = _WrittenMemory(terms, layout.header())
        scratch = [terms.const(0)] * SCRATCH_SIZE
        for _, slots in phased_slots(ops, times):
            for op in slots:
                if op.engine != "flow" or op.slot[0] != "vselect":
                    continue
                options = arithmetic_options(terms, form, scratch, op.slot)
                if layout_index:
                    result[op.index].intersection_update(options)
                else:
                    result[op.index] = options
            issue(terms, memory, scratch, slots)
    return result


def flow_calendar(preds, fixed_times, flows, horizon):
    """Schedule unit FLOW jobs exactly with the other issue cycles held fixed."""
    low = dict.fromkeys(flows, 0)
    high = dict.fromkeys(flows, horizon - 1)
    successors = defaultdict(list)
    incoming = dict.fromkeys(flows, 0)
    for dest, parents in enumerate(preds):
        for source, lag in parents.items():
            if source in flows and dest in flows:
                if not 0 <= lag <= 1:
                    raise ValueError("FLOW-only repair requires unit or zero lags")
                successors[source].append(dest)
                incoming[dest] += 1
            elif source in flows:
                high[source] = min(high[source], fixed_times[dest] - lag)
            elif dest in flows:
                low[dest] = max(low[dest], fixed_times[source] + lag)
            elif fixed_times[dest] < fixed_times[source] + lag:
                raise ValueError("fixed non-FLOW precedence violation")
    order = [job for job, n in incoming.items() if n == 0]
    for source in order:
        for dest in successors[source]:
            low[dest] = max(low[dest], low[source] + 1)
            incoming[dest] -= 1
            if not incoming[dest]:
                order.append(dest)
    if len(order) != len(flows):
        return None
    for source in reversed(order):
        for dest in successors[source]:
            high[source] = min(high[source], high[dest] - 1)
        if low[source] > high[source]:
            return None

    release = sorted((low[job], job) for job in flows)
    pending = []
    at = 0
    result = fixed_times[:]
    for tick in range(horizon):
        while at < len(release) and release[at][0] <= tick:
            job = release[at][1]
            heappush(pending, (high[job], fixed_times[job] != tick, job))
            at += 1
        if pending:
            deadline, _, job = heappop(pending)
            if deadline < tick:
                return None
            result[job] = tick
    if pending or at != len(release):
        return None
    if any(result[source] + lag > result[dest] for dest, row in enumerate(preds) for source, lag in row.items()):
        raise ValueError("reconstructed FLOW calendar violates precedence")
    return result


def new_operation(index, tick, engine, slot):
    writes, reads = slot_effects(engine, slot)
    words = lambda ranges: [word for base, size in ranges for word in range(base, base + size)]
    operation = KOp(index, tick, engine, list(slot), words(reads), words(writes))
    if any(not 0 <= word < SCRATCH_SIZE for word in (*operation.reads, *operation.writes)):
        raise ValueError("alternative uses scratch outside the machine budget")
    return operation


def repack(tape, graph, times, plan, catalog=None):
    """Repair the complete physical tape under a checked set of chosen alternatives."""
    grouped = condense(graph)
    if len(grouped.members) != len(graph.ops):
        raise ValueError("repacking currently requires singleton physical issue groups")
    if len(times) != len(graph.ops) or min(times, default=-1) < 0:
        raise ValueError("provide one nonnegative cycle for every physical issue")
    horizon = max(times) + 1
    if any(times[source] + lag > times[dest] for (source, dest), lag in graph.edges.items()):
        raise ValueError("seed violates original lifted precedence")
    ops = list(graph.ops)
    proposed_times = list(times)
    for tick, engine, slot in plan.get("startup", ()):
        supported = (engine == "valu" and slot[0] in ARITHMETIC) or (
            engine == "alu" and len(slot) == 4 and slot[0] in {"+", "-", "*", "^", "&", "|"}
        )
        if not 0 <= tick < horizon or not supported:
            raise ValueError("startup operations must be supported arithmetic inside the calendar")
        ops.append(new_operation(len(ops), tick, engine, slot))
        proposed_times.append(tick)
    if catalog is None or len(ops) != len(graph.ops):
        catalog = select_catalog(tape, ops, proposed_times)
    selected = set()
    for alternative in plan["alternatives"]:
        i = alternative["operation"]
        slot = alternative["slot"]
        if (
            not 0 <= i < len(graph.ops)
            or i in selected
            or graph.ops[i].engine != "flow"
            or graph.ops[i].slot != alternative["original"]
            or tuple(slot) not in catalog.get(i, ())
        ):
            raise ValueError("requested arithmetic alternative is absent from the paired-header catalog")
        selected.add(i)
        ops[i] = new_operation(i, proposed_times[i], "valu", slot)
    verify_same_memory(tape, ops, proposed_times, graph.ops)

    # Union the original edges with the physical dependencies of new reads and startup writes.
    placed = [
        KOp(op.index, tick, op.engine, op.slot, op.reads, op.writes)
        for op, tick in zip(ops, proposed_times, strict=True)
    ]
    updated, _ = scratch_edges(placed)
    for edge, lag in graph.edges.items():
        updated[edge] = max(lag, updated.get(edge, 0))
    group = grouped.group + list(range(len(graph.ops), len(ops)))
    preds: list[dict] = [{} for _ in ops]
    for (source, dest), lag in updated.items():
        preds[group[dest]][group[source]] = lag
    by_group = [0] * len(ops)
    for physical, gid in enumerate(group):
        by_group[gid] = proposed_times[physical]
    flows = {group[op.index] for op in ops if op.engine == "flow"}
    repaired = flow_calendar(preds, by_group, flows, horizon)
    if repaired is None:
        return None
    final = [repaired[i] for i in group]
    verify_same_memory(tape, ops, final, graph.ops)
    eligible = {op.index for op in ops if op.engine == "valu" and op.slot[0] not in NON_SHIFTABLE}
    output_view = SimpleNamespace(ops=ops)
    shifted = _recover_shifted(output_view, final, eligible)
    bundles = emit(output_view, final, shifted)
    if any(len(slots) > CAP[engine] for bundle in bundles for engine, slots in bundle.items()):
        raise ValueError("reconstructed tape exceeds a machine issue width")
    moved = sum(repaired[j] != by_group[j] for j in flows)
    return tape | {"instrs": bundles}, moved, sorted(shifted)


def read_json(path):
    data = path.read_bytes()
    return json.loads(gzip.decompress(data) if path.suffix == ".gz" else data)


def existing_plans(graph, times, catalog):
    """Offer one existing encoding at a time where fixed arithmetic can fit it."""
    at_tick = defaultdict(Counter)
    for op, tick in zip(graph.ops, times, strict=True):
        at_tick[tick][op.engine] += 1
        if op.engine == "valu" and op.slot[0] in NON_SHIFTABLE:
            at_tick[tick]["mandatory_valu"] += 1
    for i, recipes in sorted(catalog.items()):
        used = at_tick[times[i]]
        lanes = used["alu"] + VLEN * (used["valu"] + 1)
        if used["alu"] > CAP["alu"] or lanes > CAP["alu"] + VLEN * CAP["valu"]:
            continue
        for recipe in sorted(recipes):
            if used["mandatory_valu"] + (recipe[0] in NON_SHIFTABLE) <= CAP["valu"]:
                yield {"alternatives": [{"operation": i, "original": graph.ops[i].slot, "slot": recipe}]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("parent", type=Path)
    parser.add_argument("seed", type=Path, help="JSON with one cycle per physical slot in lift order")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--plan", type=Path, help="chosen arithmetic alternatives, plus optional vector startup")
    selection.add_argument("--auto-existing", action="store_true", help="try one existing alternative at a time")
    parser.add_argument("--catalog", type=Path, help="write existing optional recipes and keep choices")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not args.catalog and not args.output:
        parser.error("supply --catalog or --output")
    if args.output and not (args.plan or args.auto_existing):
        parser.error("an emitted tape needs --plan or --auto-existing")
    tape = read_json(args.parent)
    times = read_json(args.seed)["times"]
    graph = lift_tape(tape["instrs"], list(layouts(tape)))
    catalog = None
    if args.catalog or args.auto_existing:
        catalog = select_catalog(tape, graph.ops, times)
    if args.catalog and catalog is not None:
        rows = [
            {"operation": i, "tick": times[i], "keep": graph.ops[i].slot, "alternatives": sorted(options)}
            for i, options in sorted(catalog.items())
        ]
        args.catalog.write_text(json.dumps(rows, indent=2) + "\n")
    if args.output:
        plans = existing_plans(graph, times, catalog) if args.auto_existing else [read_json(args.plan)]
        result = next(
            (candidate for plan in plans if (candidate := repack(tape, graph, times, plan, catalog)) is not None),
            None,
        )
        if result is None:
            parser.error("no feasible FLOW-only retiming under these fixed non-FLOW placements")
        output, moved, shifted = result
        args.output.write_text(json.dumps(output, separators=(",", ":")) + "\n")
        slots = json.dumps(output["instrs"], separators=(",", ":")).encode()
        print(
            json.dumps(
                {
                    "cycles": len(output["instrs"]),
                    "sha256": hashlib.sha256(slots).hexdigest(),
                    "flow_moves": moved,
                    "whole_shifts": shifted,
                }
            )
        )


if __name__ == "__main__":
    main()
