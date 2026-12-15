"""Replace scalar setup with lanes of a mixed vector computed after the header load."""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
import json
import math
from pathlib import Path

from problem import SCRATCH_SIZE, VLEN
from scripts.kernel_lift import CAP
from scripts.output_paths import require_distinct_outputs
from scripts.research.affine_select_repack import issue, layouts, read_json
from scripts.research.constant_issue_repair import checked_ops, instruction_digest
from scripts.research.constant_splat_calendar import BINARY, compute
from scripts.research.physical_operand_sharing import operand_dialect
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms

TICK = 1
OPS = (*BINARY, ">>", "<<")


class RequiredRowsUnavailable(ValueError):
    """No incumbent for this cut. A rejected rewrite is a separate error."""

    def __init__(self, report):
        super().__init__(f"no cover for required rows: {report['status']}")
        self.report = report


@dataclass(frozen=True)
class Target:
    index: int
    readers: tuple  # (operation, argument, encoded lane offset)
    value: tuple[int, int]
    last_read: int


@dataclass(frozen=True)
class Offer:
    bank: int
    instruction: tuple
    lanes: dict[int, int]  # Replaced operation -> its lane in the new bank.


def value_at(op, left, right):
    if left is None or right is None:
        return None
    if op == ">>":
        return left >> right
    if op == "<<":
        return (left << right) & 0xFFFFFFFF
    return compute(op, left, right)


def analyze(tape, engine="valu"):
    bank_width = VLEN if engine == "valu" else 1
    header_layouts = layouts(tape, require_complete=True)
    nodes = tape.get("n_nodes", header_layouts[0].n_nodes)
    if type(nodes) is not int or nodes != header_layouts[0].n_nodes:
        raise ValueError("n_nodes must match the complete benchmark tree")
    if tape.get("relaxed_scratch"):
        raise ValueError("requires physical machine scratch")
    ops = checked_ops(tape)
    blocks = [[] for _ in tape["instrs"]]
    for op in ops:
        blocks[op.cycle].append(op)

    holders = [None] * SCRATCH_SIZE
    readers = defaultdict(list)
    # A bank must hold its prior value across every original read until its
    # first overwrite. Reads at the insertion tick see pre-bundle scratch.
    next_write = [len(blocks)] * SCRATCH_SIZE
    protected = set()
    for tick, block in enumerate(blocks):
        for op in block:
            for arg, offset, address, width in operand_dialect(op.engine, op.slot):
                for word in range(address, address + width):
                    readers[holders[word]].append((op.index, arg, offset, width))
                    if tick > TICK and next_write[word] == len(blocks):
                        protected.add(word)
        for op in block:
            for word in op.writes:
                holders[word] = op.index
                if tick >= TICK:
                    next_write[word] = min(next_write[word], tick)

    results = defaultdict(list)
    entries = []
    for layout in header_layouts:
        terms = AliasTerms()
        scratch = [terms.const(0)] * SCRATCH_SIZE
        memory = _WrittenMemory(terms, layout.header())
        for tick, block in enumerate(blocks):
            if tick == TICK:
                entries.append([terms.const_value(v) for v in scratch])
            issue(terms, memory, scratch, block)
            for op in block:
                if tick < TICK or len(op.writes) != 1:
                    continue
                if op.slot[0] not in (*BINARY, "<<", ">>", "<", "==", "add_imm", "const"):
                    continue
                results[op.index].append(terms.const_value(scratch[op.writes[0]]))

    targets = {}
    for index, pair in results.items():
        uses = readers[index]
        if None in pair or not uses or any(width != 1 or ops[i].cycle <= TICK for i, _, _, width in uses):
            continue
        targets[index] = Target(
            index, tuple((i, a, o) for i, a, o, _ in uses), tuple(pair), max(ops[i].cycle for i, *_ in uses)
        )
    room = CAP[engine] - len(tape["instrs"][TICK].get(engine, ())) if len(blocks) > TICK and tape["instrs"][TICK] else 0
    available = sorted(
        (
            (min(next_write[a : a + bank_width]), a)
            for a in range(SCRATCH_SIZE - bank_width + 1)
            if protected.isdisjoint(range(a, a + bank_width))
        ),
        reverse=True,
    )
    banks = []
    for stop, base in available:
        if len(banks) >= room or stop <= TICK:
            break
        if all(abs(base - other) >= bank_width for _, other in banks):
            banks.append((stop, base))
    return ops, targets, list(zip(*entries, strict=True)), banks


def offers_for(state, targets, banks, width):
    views = {}
    for address in range(len(state) - width + 1):
        views.setdefault(tuple(state[address : address + width]), address)
    by_value = defaultdict(list)
    for target in targets.values():
        by_value[target.value].append(target)
    offers = {}
    for a, left in views.items():
        for b, right in views.items():
            for op in OPS:
                # Avoid introducing unbounded Python intermediate left shifts,
                # including in lanes whose results are otherwise unused.
                if op == "<<" and any(n is None or n >= 32 for lane in b for n in lane):
                    continue
                matching = {}
                for lane, (x, y) in enumerate(zip(a, b, strict=True)):
                    value = tuple(value_at(op, l, r) for l, r in zip(x, y, strict=True))
                    for target in by_value.get(value, ()):
                        matching.setdefault(target.index, lane)
                for stop, base in banks:
                    lanes = {
                        i: l
                        for i, l in matching.items()
                        if targets[i].last_read <= stop
                        and all(base + l >= offset for _, _, offset in targets[i].readers)
                    }
                    if lanes:
                        key = (base, frozenset(lanes))
                        offers.setdefault(key, Offer(base, (op, base, left, right), lanes))
    return list(offers.values())


def choose(offers, ops, preferred, budget, banks, required=()):
    """Select recipes; `required` rows (engine, tick, count) must each retire at least `count` issues."""
    from ortools.sat.python import cp_model

    # Distinct placements of a recipe that retires the same definitions have
    # the same objective and consumers. Project the placements out of CP-SAT.
    groups = defaultdict(dict)
    for offer in offers:
        groups[tuple(sorted(offer.lanes))][offer.bank] = offer
    coverage = sorted(groups)
    model = cp_model.CpModel()
    gates = [model.new_bool_var("") for _ in coverage]
    choices = [frozenset(groups[key]) for key in coverage]
    subsets = {frozenset()}
    for eligible in set(choices):
        subsets.update([existing | eligible for existing in subsets])
    # Hall: at most |S| selected recipes can have all their banks inside S.
    # Any violating set of recipes generates one of the enumerated unions.
    for bank_set in sorted(subsets, key=lambda x: (len(x), sorted(x))):
        terms = [gate for gate, eligible in zip(gates, choices, strict=True) if eligible <= bank_set]
        if len(terms) > len(bank_set):
            model.add(sum(terms) <= len(bank_set))
    replacements = defaultdict(list)
    for key, gate in zip(coverage, gates, strict=True):
        for i in key:
            replacements[i].append(gate)
    removed, hot = [], []
    retired = {}
    for i, choices in replacements.items():
        active = model.new_bool_var("")
        model.add_max_equality(active, choices)
        removed.append(active)
        retired[i] = active
        if any(ops[i].engine == port and start <= ops[i].cycle < stop for port, start, stop in preferred):
            hot.append(active)
    for port, tick, count in required:
        candidates = [a for i, a in retired.items() if ops[i].engine == port and ops[i].cycle == tick]
        if len(candidates) < count:
            return [], dict(status="INFEASIBLE", deterministic_time=0.0, distinct_covers=len(coverage))
        model.add(sum(candidates) >= count)
    # Clear pressure windows, minimizing the number of new issues used to do so.
    # Among equal answers keep any other scalar definitions those issues supply.
    primary = sum(hot if preferred else removed)
    n = len(replacements) + 1
    model.maximize(n * ((len(banks) + 1) * primary - sum(gates)) + sum(removed))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    keys = []
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        keys = [key for key, gate in zip(coverage, gates, strict=True) if solver.boolean_value(gate)]

    # There are at most twelve disjoint banks. Give the earliest replacement
    # the longest-lived available bank that still permits a complete matching.
    @lru_cache(None)
    def assign(index, occupied):
        if index == len(keys):
            return ()
        for j, (_, base) in enumerate(banks):
            if occupied & (1 << j) or base not in groups[keys[index]]:
                continue
            remaining = assign(index + 1, occupied | (1 << j))
            if remaining is not None:
                return (base, *remaining)
        return None

    placed = assign(0, 0)
    if placed is None:
        raise AssertionError("selected recipes have no physical placement")
    selected = [groups[key][base] for key, base in zip(keys, placed, strict=True)]
    return selected, dict(
        status=solver.status_name(status),
        deterministic_time=solver.response_proto.deterministic_time,
        objective=solver.objective_value if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None,
        objective_bound=solver.best_objective_bound if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None,
        distinct_covers=len(coverage),
    )


def verify_rewrite(tape, source, result, retired, engine, added):
    """Compare all surviving reads, including unused loads, before each bundle commits."""
    before = [[] for _ in tape["instrs"]]
    after = [[] for _ in before]
    for op in source:
        before[op.cycle].append(op)
    for op in result:
        after[op.cycle].append(op)
    inserted = {op.index for op in [op for op in after[TICK] if op.engine == engine][-added:]}
    for layout in layouts(tape, require_complete=True):
        terms = AliasTerms()
        memories = [_WrittenMemory(terms, layout.header()) for _ in range(2)]
        old, new = ([terms.const(0)] * SCRATCH_SIZE for _ in range(2))
        for left, right in zip(before, after, strict=True):
            surviving = (op for op in left if op.index not in retired)
            original_slots = (op for op in right if op.index not in inserted)
            for a, b in zip(surviving, original_slots, strict=True):
                if (a.engine, a.slot[0], a.writes) != (b.engine, b.slot[0], b.writes):
                    raise ValueError("surviving operation changed")
                reads = operand_dialect(a.engine, a.slot)
                for (_, _, x, w), (_, _, y, v) in zip(reads, operand_dialect(b.engine, b.slot), strict=True):
                    if old[x : x + w] != new[y : y + v]:
                        raise ValueError(f"operand differs at tick {a.cycle} under the {layout.forest_p}-word header")
            issue(terms, memories[0], old, left)
            issue(terms, memories[1], new, right)
        original, candidate = memories
        if original.written != candidate.written or any(
            original.load(terms.const(addr)) != candidate.load(terms.const(addr)) for addr in original.written
        ):
            raise ValueError(f"final memory differs under the {layout.forest_p}-word header")


def materialize(tape, *, engine="valu", preferred=(), deterministic_time=1.0, required=()):
    """Materialize header-derived recipes.

    `required` holds (engine, tick, count) capacity rows from a later pass (for example the
    overflow that blocks an inverse-affine package): the selection must retire at least `count`
    issues of that engine at that tick, or a ValueError is raised. Empty by default.
    """
    if engine not in ("alu", "valu"):
        raise ValueError("expected an ALU or VALU materialization port")
    if not math.isfinite(deterministic_time) or deterministic_time <= 0:
        raise ValueError("deterministic budget must be finite and positive")
    for port, start, stop in preferred:
        if (
            port not in ("load", "flow", "alu")
            or type(start) is not int
            or type(stop) is not int
            or not 0 <= start < stop
        ):
            raise ValueError("expected a scalar issue port and nonempty cycle interval")
    for port, tick, count in required:
        if port not in CAP or type(tick) is not int or type(count) is not int or tick < 0 or count < 1:
            raise ValueError("expected required rows (engine, tick >= 0, count >= 1)")
    ops, targets, state, banks = analyze(tape, engine)
    offers = offers_for(state, targets, banks, VLEN if engine == "valu" else 1) if banks else []
    selected, report = choose(offers, ops, preferred, deterministic_time, banks, required)
    report["offers"] = len(offers)
    if required:
        report["required"] = [list(row) for row in required]
        if report["status"] in ("INFEASIBLE", "UNKNOWN"):
            raise RequiredRowsUnavailable(report)
        if report["status"] not in ("OPTIMAL", "FEASIBLE"):
            raise ValueError(f"cover solve failed: {report['status']}")
    if not selected:
        return tape, report
    rewrites, removed = {}, set()
    for offer in selected:
        for i, lane in offer.lanes.items():
            if i in removed:
                continue
            removed.add(i)
            for reader, arg, offset in targets[i].readers:
                rewrites[reader, arg] = offer.bank + lane - offset
    # Preserve original engine keys (including a counted, empty engine row).
    bundles = [{engine: [] for engine in bundle} for bundle in tape["instrs"]]
    for op in ops:
        if op.index in removed:
            continue
        slot = op.slot.copy()
        for arg, _, _, _ in operand_dialect(op.engine, slot):
            if (op.index, arg) in rewrites:
                slot[arg] = rewrites[op.index, arg]
        bundles[op.cycle][op.engine].append(slot)
    bundles[TICK].setdefault(engine, []).extend(list(o.instruction) for o in selected)
    for original, row in zip(tape["instrs"], bundles, strict=True):
        if any(row.values()):
            for port, slots in original.items():
                if slots and not row[port]:
                    del row[port]
    result = tape | {"instrs": bundles}
    if "physical_postpass" in result:
        report["parent_physical_postpass"] = result.pop("physical_postpass")
    new_ops = checked_ops(result)
    # All memory operations retain their original tick. Every modified scalar
    # source equals its original word on both layouts throughout the read.
    verify_rewrite(tape, ops, new_ops, removed, engine, len(selected))
    report.update(
        added=[list(o.instruction) for o in selected],
        removed=[(ops[i].cycle, ops[i].engine, ops[i].slot) for i in sorted(removed)],
        source_sha256=instruction_digest(tape["instrs"]),
        result_sha256=instruction_digest(bundles),
    )
    return result, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--engine", choices=("alu", "valu"), default="valu")
    parser.add_argument("--prefer", nargs=3, metavar=("PORT", "START", "STOP"), action="append", default=[])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--deterministic-time", type=float, default=1.0)
    args = parser.parse_args()
    try:
        require_distinct_outputs((args.out,), inputs=(args.tape,))
        result, report = materialize(
            read_json(args.tape),
            engine=args.engine,
            preferred=[(e, int(a), int(b)) for e, a, b in args.prefer],
            deterministic_time=args.deterministic_time,
        )
        with args.out.open("x") as stream:
            stream.write(json.dumps(result, separators=(",", ":")) + "\n")
        print(json.dumps(report, indent=2))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
