"""Synthesize lane-uniform constants in spare slots of an already allocated physical tape."""

from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

from problem import SCRATCH_SIZE, VLEN
from scripts.inspect_schedule import slot_effects
from scripts.kernel_lift import CAP
from scripts.research.affine_select_repack import issue, layouts, new_operation, read_json, verify_same_memory
from scripts.research.pinned_native_hash_rebinding import Versions
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms

MASK = (1 << 32) - 1
BINARY = ("-", "+", "^", "*", "&", "|")
PURE = frozenset((*BINARY, "<<", ">>", "==", "<", "multiply_add", "vbroadcast", "const", "add_imm"))
Slot = tuple[int, str, tuple]


@dataclass(frozen=True)
class Recipe:
    goal: Slot
    mode: str
    removed: frozenset[Slot]
    inserted: tuple[Slot, ...]

    @property
    def lanes_saved(self):
        return work(self.removed) - work(self.inserted)

    def rank(self):
        nvector = sum(engine == "valu" for _, engine, _ in self.inserted)
        return -self.lanes_saved, nvector, len(self.inserted), self.inserted


def work(slots):
    return sum(VLEN if engine == "valu" else engine == "alu" for _, engine, _ in slots)


def source_slots(tape):
    return [
        (tick, engine, tuple(slot))
        for tick, bundle in enumerate(tape["instrs"])
        for engine, slots in bundle.items()
        for slot in slots
    ]


def operations(slots):
    return [new_operation(i, tick, engine, slot) for i, (tick, engine, slot) in enumerate(slots)]


def paired_constants(tape):
    """Follow actual reads/writes, intersecting word constants across both headers."""
    ops = operations(source_slots(tape))
    bundles: list[list] = [[] for _ in tape["instrs"]]
    for op in ops:
        bundles[op.cycle].append(op)
    common: list[list[int | None]] = []
    for j, layout in enumerate(layouts(tape)):
        terms = AliasTerms()
        memory = _WrittenMemory(terms, layout.header())
        scratch = [terms.const(0)] * SCRATCH_SIZE
        for tick, slots in enumerate([*bundles, []]):
            values = [terms.const_value(value) for value in scratch]
            if j == 0:
                common.append(values)
            else:
                common[tick] = [a if a == b else None for a, b in zip(common[tick], values, strict=True)]
            issue(terms, memory, scratch, slots)
    return common


def write_words(slot):
    _, engine, instruction = slot
    writes, _ = slot_effects(engine, instruction)
    return (word for base, width in writes for word in range(base, base + width))


def dead_setup(goal, versions):
    """Collect pure producers with no readers outside the replaced subgraph."""
    removed = {goal}
    pending = [goal]
    while pending:
        for _, parent in versions.inputs[pending.pop()]:
            if parent is None or parent in removed or parent[2][0] not in PURE:
                continue
            if all(all(reader in removed for reader in versions.readers[word, parent]) for word in write_words(parent)):
                removed.add(parent)
                pending.append(parent)
    return frozenset(removed)


def replacement_window(goal, removed, versions, horizon):
    low, high = 0, horizon - 1
    for word in write_words(goal):
        history = versions.writes[word]
        i = bisect_left(versions.ticks[word], goal[0])
        previous = next((s for s in reversed(history[:i]) if s not in removed), None)
        following = next((s for s in history[i + 1 :] if s not in removed), None)
        if previous is not None:
            low = max(low, previous[0] + 1)
        if following is not None:
            high = min(high, following[0] - 1)
        for reader in versions.readers[word, previous]:
            if reader not in removed:
                low = max(low, reader[0])
        for reader in versions.readers[word, goal]:
            if reader not in removed:
                high = min(high, reader[0] - 1)
    return low, high


def compute(op, a, b):
    if op == "-":
        return (a - b) & MASK
    if op == "+":
        return (a + b) & MASK
    if op == "*":
        return (a * b) & MASK
    if op == "^":
        return a ^ b
    if op == "&":
        return a & b
    if op == "|":
        return a | b
    raise ValueError(f"unsupported constant operation {op!r}")


def available_words(tick, constants, versions, removed, dest):
    """Keep common constants whose physical producer remains in the tape."""
    words = {}
    for address, value in enumerate(constants[tick]):
        if value is None or dest <= address < dest + VLEN or value in words:
            continue
        history, position = versions.neighbors(address, tick)
        if position and history[position - 1] in removed:
            continue
        words[value] = address
    return words


def scalar_op(target, available):
    # Prefer the earlier ALU operations in BINARY on ties and use the first
    # physical representative of a proved constant. Addition/subtraction can
    # resolve the matching second operand by lookup.
    for opcode in BINARY:
        for a, left in available.items():
            if opcode == "-":
                b = (a - target) & MASK
            elif opcode == "+":
                b = (target - a) & MASK
            elif opcode == "^":
                b = target ^ a
            else:
                b = next((v for v in available if compute(opcode, a, v) == target), None)
            if b is not None and b in available:
                return opcode, left, available[b]
    return None


def proposals(tape, constants, versions):
    occupied = [Counter({engine: len(slots) for engine, slots in bundle.items()}) for bundle in tape["instrs"]]
    horizon = len(occupied)
    for goal in sorted(versions.slots):
        tick, engine, slot = goal
        if engine != "valu" or slot[0] not in PURE:
            continue
        dest = slot[1]
        target = constants[tick + 1][dest]
        if target is None or any(x != target for x in constants[tick + 1][dest : dest + VLEN]):
            continue
        removed = dead_setup(goal, versions)
        if work(removed) <= VLEN:
            continue
        low, high = replacement_window(goal, removed, versions, horizon)
        free = Counter((d, e) for d, e, _ in removed)

        def spare(cycle, engine):
            return CAP[engine] - occupied[cycle][engine] + free[cycle, engine]

        plans = {}
        scalar = None
        for cycle in range(low, high + 1):
            words = available_words(cycle, constants, versions, removed, dest)
            if spare(cycle, "valu") >= 1:
                if target in words:
                    broadcast = ((cycle, "valu", ("vbroadcast", dest, words[target])),)
                    plans.setdefault("broadcast", Recipe(goal, "broadcast", removed, broadcast))
                if scalar is not None:
                    broadcast = (scalar, (cycle, "valu", ("vbroadcast", dest, dest)))
                    plans.setdefault("scalar-and-broadcast", Recipe(goal, "scalar-and-broadcast", removed, broadcast))
            if spare(cycle, "alu") < 1:
                continue
            pair = scalar_op(target, words)
            if pair is None:
                continue
            opcode, left, right = pair
            if scalar is None:
                scalar = (cycle, "alu", (opcode, dest, left, right))
            if spare(cycle, "alu") >= VLEN:
                lanes = tuple((cycle, "alu", (opcode, dest + k, left, right)) for k in range(VLEN))
                plans.setdefault("scalar-lanes", Recipe(goal, "scalar-lanes", removed, lanes))
        yield from plans.values()


def apply(tape, plan):
    remaining = [slot for slot in source_slots(tape) if slot not in plan.removed]
    bundles: list[dict] = [{} for _ in tape["instrs"]]
    for tick, engine, slot in (*remaining, *plan.inserted):
        bundles[tick].setdefault(engine, []).append(list(slot))
    if any(len(items) > CAP[engine] for bundle in bundles for engine, items in bundle.items()):
        raise ValueError("a synthesized setup exceeds a physical issue width")
    reference = operations(source_slots(tape))
    altered = operations(source_slots({"instrs": bundles}))
    verify_same_memory(tape, altered, [op.cycle for op in altered], reference)
    return tape | {"instrs": bundles}


def digest(tape):
    payload = json.dumps(tape["instrs"], separators=(",", ":")).encode()
    return hashlib.sha256(payload).hexdigest()


def describe(plan):
    return {
        "goal": plan.goal,
        "mode": plan.mode,
        "removed": sorted(plan.removed),
        "inserted": plan.inserted,
        "lanes_saved": plan.lanes_saved,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--mode", choices=("auto", "scalar-lanes", "scalar-and-broadcast", "broadcast"), default="auto")
    args = parser.parse_args()
    tape = read_json(args.tape)
    constants = paired_constants(tape)
    candidates = sorted(
        (
            plan
            for plan in proposals(tape, constants, Versions(tape["instrs"]))
            if plan.lanes_saved > 0 and (args.mode == "auto" or args.mode == plan.mode)
        ),
        key=Recipe.rank,
    )
    rejected = []
    for plan in candidates:
        try:
            result = apply(tape, plan)
        except ValueError as exc:
            rejected.append(describe(plan) | {"reason": str(exc)})
            continue
        args.out.write_text(json.dumps(result, separators=(",", ":")) + "\n")
        args.report.write_text(
            json.dumps(
                {
                    "parent_sha256": digest(tape),
                    "result_sha256": digest(result),
                    "candidate_count": len(candidates),
                    "chosen": describe(plan),
                    "rejected": rejected,
                },
                indent=2,
            )
            + "\n"
        )
        print(digest(result), plan.mode, plan.lanes_saved)
        return
    parser.error("no smaller verified constant setup for the requested mode")


if __name__ == "__main__":
    main()
