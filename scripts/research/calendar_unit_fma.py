"""Lower proven unit FMAs and prune dead scratch work on a fixed issue calendar."""

import argparse
from collections import Counter
from itertools import groupby
import json
from pathlib import Path

from problem import SCRATCH_SIZE, VLEN
from scripts.research.scratch_order_cut import decode
from verification.packet_layout_frame import compare

WORD_MASK = (1 << 32) - 1
PURE_ARITHMETIC = {"+", "-", "*", "^", "&", "|", "<", "==", "vbroadcast", "multiply_add"}


def _constant(engine, slot, constants):
    opcode = slot[0]
    if engine == "load" and opcode == "const":
        return slot[2] & WORD_MASK
    if engine == "valu" and opcode == "vbroadcast":
        return constants.get(slot[2])
    if engine in {"valu", "alu"} and opcode == "==" and slot[2] == slot[3]:
        return 1
    if engine == "flow" and opcode == "add_imm" and slot[2] in constants:
        return (constants[slot[2]] + slot[3]) & WORD_MASK
    return None


def _unit_fma(slot, constants):
    _, dest, left, right, addend = slot
    for scale, source in ((left, right), (right, left)):
        value = constants.get(scale)
        if value in (1, WORD_MASK) and all(constants.get(scale + lane) == value for lane in range(1, VLEN)):
            return ["+" if value == 1 else "-", dest, addend, source]
    return None


def _removable(engine, opcode):
    if engine in {"alu", "valu"}:
        return opcode in PURE_ARITHMETIC
    if engine == "load":
        return opcode == "const"
    return engine == "flow" and opcode in {"add_imm", "select", "vselect"}


def rewrite(tape, *, lower_fmas=True):
    """Return a live, rewritten tape for an entirely straight-line whole kernel.

    Final scratch contents are internal. All potentially observable instructions
    and the issue cycles of all retained instructions are preserved.
    """
    ops = decode(tape, split_binary=False)
    constants = {}
    previous_writers = {}
    slots, dependencies = [], []
    changed = set()
    for _, bundle in groupby(ops, key=lambda op: op.cycle):
        pending = []
        for op in bundle:
            if any(not 0 <= word < SCRATCH_SIZE for word in (*op.reads, *op.writes)):
                raise ValueError("scratch operand out of bounds")
            slot, reads = op.slot, op.reads
            if lower_fmas and op.engine == "valu" and slot[0] == "multiply_add":
                replacement = _unit_fma(slot, constants)
                if replacement is not None:
                    slot = replacement
                    reads = [base + lane for base in slot[2:] for lane in range(VLEN)]
                    changed.add(op.index)
            slots.append(slot)
            dependencies.append({previous_writers[word] for word in reads if word in previous_writers})
            pending.append((op.writes, op.index, _constant(op.engine, op.slot, constants)))
        # All issues in one bundle see the state before its writes commit.
        for writes, index, value in pending:
            for word in writes:
                previous_writers[word] = index
                if value is None:
                    constants.pop(word, None)
                else:
                    constants[word] = value

    live = set()
    for op in reversed(ops):
        if op.index in live or not _removable(op.engine, slots[op.index][0]):
            live.add(op.index)
            live.update(dependencies[op.index])

    result = [{engine: [] for engine in bundle} for bundle in tape]
    removed = Counter()
    for op in ops:
        if op.index in live:
            result[op.cycle][op.engine].append(slots[op.index])
        else:
            removed[f"{op.engine}:{op.slot[0]}"] += 1
    for tick, bundle in enumerate(result):
        # Both benchmark interpreters count a bundle when it has an engine key.
        result[tick] = {engine: slots for engine, slots in bundle.items() if slots} or bundle
    return result, {"lowered_live_fmas": len(changed & live), "removed_pure_slots": dict(removed)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--dce-only", action="store_true", help="measure scratch DCE independently of the FMA rule")
    args = parser.parse_args()
    if args.kernel.resolve() == args.out.resolve():
        parser.error("the rewritten tape needs its own output path")
    source = json.loads(args.kernel.read_text())
    original = source["instrs"]
    result, report = rewrite(original, lower_fmas=not args.dce_only)
    if compare(original, result) != "PROVED":
        raise ValueError("the ordered physical memory effects could not be proved equal")
    args.out.write_text(json.dumps(source | {"instrs": result}, separators=(",", ":")) + "\n")
    print(json.dumps(report | {"physical_memory_equivalence": "PROVED"}))


if __name__ == "__main__":
    main()
