"""Share proved equal scratch operands and remove unneeded producers without retiming."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path

from problem import SCRATCH_SIZE, VLEN
from scripts.kernel_lift import CAP
from scripts.output_paths import require_distinct_outputs
from scripts.research.affine_select_repack import issue, layouts, new_operation, read_json, verify_same_memory
from scripts.research.frozen_region import straight_line_slot_effects
from scripts.research.solver_budget import budget_stop
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms, MemLayout

WEIGHT = {"alu": 1, "valu": VLEN, "flow": 1, "load": 1, "store": 1}


def is_observer(op):
    return (
        op.engine == "store"
        or op.engine == "load"
        and op.slot[0] != "const"
        or op.engine in ("alu", "valu")
        and op.slot[0] in ("//", "cdiv", "%")
    )


@dataclass(frozen=True)
class Choice:
    address: int
    writers: frozenset[int]


@dataclass(frozen=True)
class Operand:
    arg: int
    offset: int
    original: Choice
    options: tuple[Choice, ...]


def operand_dialect(engine, slot):
    """Map actual scratch reads to their encoded operand positions."""
    _, reads = straight_line_slot_effects(engine, slot)
    offset = slot[3] if slot[0] == "load_offset" else 0
    if not 0 <= offset < VLEN:
        raise ValueError("load_offset requires an in-vector lane offset")
    first = 1 if engine == "store" else 2
    result = []
    for arg, (address, width) in enumerate(reads, start=first):
        if slot[arg] + offset != address or width not in (1, VLEN):
            raise ValueError("unsupported physical operand encoding")
        result.append((arg, offset, address, width))
    return result


def choices_for(original, equal, writer, width, offset):
    """Keep one safe physical representative of each inclusion-minimal writer set."""

    def choice(address: int) -> Choice:
        return Choice(address, frozenset(j for j in writer[address : address + width] if j >= 0))

    baseline = choice(original)
    unique: dict[frozenset[int], Choice] = {baseline.writers: baseline}
    for address in equal:
        if address < offset:
            continue
        current = choice(address)
        if not current.writers:
            return baseline, (current,)
        unique.setdefault(current.writers, current)
    minimal: list[Choice] = []
    for current in sorted(unique.values(), key=lambda c: len(c.writers)):
        if not any(option.writers <= current.writers for option in minimal):
            minimal.append(current)
    return baseline, tuple(minimal)


def collect(tape):
    """Discover alternatives using the original, paired, pre-cycle scratch values."""
    states = []
    for layout in layouts(tape):
        terms = AliasTerms()
        states.append((terms, _WrittenMemory(terms, layout.header()), [terms.const(0)] * SCRATCH_SIZE))
    writers = [-1] * SCRATCH_SIZE
    ops, operands = [], []
    for tick, bundle in enumerate(tape["instrs"]):
        for engine, slots in bundle.items():
            if engine not in WEIGHT or len(slots) > CAP[engine]:
                raise ValueError(f"unsupported engine or capacity at tick {tick}: {engine}")
        signature = tuple(zip(*(state[2] for state in states), strict=True))
        scalar, vector = defaultdict(list), defaultdict(list)
        for i, word in enumerate(signature):
            scalar[word].append(i)
        for i in range(SCRATCH_SIZE - VLEN + 1):
            vector[signature[i : i + VLEN]].append(i)
        pending = {}
        current_bundle = []
        for engine, slots in bundle.items():
            for slot in slots:
                reads = operand_dialect(engine, slot)
                op = new_operation(len(ops), tick, engine, slot)
                ops.append(op)
                current_bundle.append(op)
                for word in op.writes:
                    if word in pending:
                        raise ValueError(f"ambiguous scratch writer at tick {tick}, address {word}")
                    pending[word] = op.index
                inputs = []
                for arg, offset, address, width in reads:
                    equal = scalar[signature[address]] if width == 1 else vector[signature[address : address + VLEN]]
                    original, options = choices_for(address, equal, writers, width, offset)
                    inputs.append(Operand(arg, offset, original, options))
                operands.append(tuple(inputs))
        for word, producer in pending.items():
            writers[word] = producer
        for terms, memory, scratch in states:
            issue(terms, memory, scratch, current_bundle)
    return ops, operands


def producer_sets(ops, operands):
    """Close mandatory dependencies and discard producers with no residual path to an observer."""
    forced = {op.index for op in ops if is_observer(op)}
    queue = sorted(forced)
    for index in queue:
        for operand in operands[index]:
            common = frozenset.intersection(*(choice.writers for choice in operand.options))
            queue.extend(sorted(common - forced))
            forced.update(common)
    reachable = set(forced)
    queue = sorted(forced)
    for index in queue:
        for operand in operands[index]:
            if any(choice.writers <= forced for choice in operand.options):
                continue
            needed = set().union(*(choice.writers for choice in operand.options))
            queue.extend(sorted(needed - reachable))
            reachable.update(needed)
    return forced, reachable


def solve(ops, operands, *, deterministic_time, wall_backstop):
    """Minimize weighted kept instructions, with memory observers forced."""
    forced, reachable = producer_sets(ops, operands)
    optional = sorted(reachable - forced)
    cost = sum(WEIGHT[ops[i].engine] for i in forced)
    info = {
        "forced": len(forced),
        "optional": len(optional),
        "unreachable": len(ops) - len(reachable),
        "forced_cost": cost,
        "configured_deterministic_time": deterministic_time,
        "configured_wall_backstop": wall_backstop,
    }
    if not optional:
        return forced, info | {
            "status": "OPTIMAL",
            "stop": "forced",
            "deterministic_time": 0.0,
            "objective": cost,
            "bound": cost,
            "solver": None,
        }

    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    keep = {i: model.new_bool_var(f"keep_{i}") for i in optional}
    support = {}
    for i in sorted(reachable):
        for operand in operands[i]:
            if any(choice.writers <= forced for choice in operand.options):
                continue
            alternatives = []
            for choice in operand.options:
                deps = tuple(sorted(choice.writers - forced))
                if len(deps) == 1:
                    alternatives.append(keep[deps[0]])
                else:
                    if deps not in support:
                        both = model.new_bool_var("keep_recipe")
                        model.add_bool_and(keep[j] for j in deps).only_enforce_if(both)
                        support[deps] = both
                    alternatives.append(support[deps])
            if i in keep:
                alternatives.append(~keep[i])
            model.add_bool_or(alternatives)
    model.minimize(sum(WEIGHT[ops[i].engine] * keep[i] for i in optional))
    for variable in keep.values():
        model.add_hint(variable, 1)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.interleave_search = True
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = deterministic_time
    solver.parameters.max_time_in_seconds = wall_backstop
    code = solver.solve(model)
    status = solver.status_name(code)
    response = solver.response_proto
    feasible = code in (cp_model.FEASIBLE, cp_model.OPTIMAL)
    kept = forced | {i for i in optional if solver.boolean_value(keep[i])} if feasible else set(range(len(ops)))
    return kept, info | {
        "status": status,
        "stop": budget_stop(status, response.deterministic_time, deterministic_time, response.wall_time, wall_backstop),
        "deterministic_time": response.deterministic_time,
        "solver": "OR-Tools CP-SAT",
        "workers": 1,
        "seed": 0,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
        "objective": cost + solver.objective_value if feasible else None,
        "bound": cost + solver.best_objective_bound if feasible else None,
    }


def rebuild(tape, ops, operands, kept):
    """Re-emit original issue cycles, checking every selected recipe against the keep set."""
    bundles: list[dict] = [{} for _ in tape["instrs"]]
    altered, removed, rebound = [], [], []
    for op, inputs in zip(ops, operands, strict=True):
        if op.index not in kept:
            if is_observer(op):
                raise ValueError("producer selection removed an observable instruction")
            removed.append({"index": op.index, "cycle": op.cycle, "engine": op.engine, "slot": op.slot})
            continue
        slot = op.slot.copy()
        for operand in inputs:
            if operand.original.writers <= kept:
                continue
            choice = next((option for option in operand.options if option.writers <= kept), None)
            if choice is None:
                raise ValueError(f"producer selection cannot supply operand {operand.arg} of slot {op.index}")
            slot[operand.arg] = choice.address - operand.offset
            rebound.append(
                {
                    "index": op.index,
                    "arg": operand.arg,
                    "offset": operand.offset,
                    "old_address": operand.original.address,
                    "new_address": choice.address,
                    "writers": sorted(choice.writers),
                }
            )
        altered.append(new_operation(len(altered), op.cycle, op.engine, slot))
        bundles[op.cycle].setdefault(op.engine, []).append(slot)
    verify_same_memory(tape, altered, [op.cycle for op in altered], ops)
    return tape | {"instrs": bundles}, removed, rebound


def instruction_sha(tape):
    return hashlib.sha256(json.dumps(tape["instrs"], separators=(",", ":")).encode()).hexdigest()


def share(tape, *, deterministic_time, wall_backstop):
    if not all(math.isfinite(n) and n > 0 for n in (deterministic_time, wall_backstop)):
        raise ValueError("finite positive deterministic and wall limits are required")
    if tape.get("relaxed_scratch"):
        raise ValueError("physical sharing requires the machine scratch budget")
    shape = MemLayout.from_metadata(tape, require_complete=True)
    ops, operands = collect(tape)
    kept, info = solve(ops, operands, deterministic_time=deterministic_time, wall_backstop=wall_backstop)
    result, removed, rebound = rebuild(tape, ops, operands, kept)
    report = info | {
        "shape": {"forest_height": shape.forest_height, "batch_size": shape.batch_size, "rounds": shape.rounds},
        "parent_instruction_sha256": instruction_sha(tape),
        "result_instruction_sha256": instruction_sha(result),
        "parent_nonempty_bundles": sum(bool(b) for b in tape["instrs"]),
        "result_nonempty_bundles": sum(bool(b) for b in result["instrs"]),
        "removed_counts": dict(Counter(slot["engine"] for slot in removed)),
        "removed": removed,
        "rebound": rebound,
        "verified_headers": [layout.forest_p for layout in layouts(tape)],
    }
    return result, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--deterministic-time", type=float, default=10)
    parser.add_argument("--wall-backstop", type=float, default=300)
    args = parser.parse_args()
    try:
        require_distinct_outputs((args.out, args.report), inputs=(args.tape,))
        tape, report = share(
            read_json(args.tape), deterministic_time=args.deterministic_time, wall_backstop=args.wall_backstop
        )
        require_distinct_outputs((args.out, args.report), inputs=(args.tape,))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    args.out.write_text(json.dumps(tape, separators=(",", ":")) + "\n")
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    print(report["status"], report["deterministic_time"], report["removed_counts"])


if __name__ == "__main__":
    main()
