"""Repack scratch operands without rescheduling a straight-line VLIW tape."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from problem import SCRATCH_SIZE, SLOT_LIMITS
from scripts.inspect_schedule import slot_effects

ARITHMETIC = frozenset(("+", "-", "*", "//", "cdiv", "^", "&", "|", "<<", ">>", "%", "<", "=="))
SLOT_FORMS = {
    "valu": {"vbroadcast": (3, (1, 2)), "multiply_add": (5, (1, 2, 3, 4))},
    "load": {"load": (3, (1, 2)), "vload": (3, (1, 2)), "load_offset": (4, (1, 2)), "const": (3, (1,))},
    "flow": {"select": (5, (1, 2, 3, 4)), "vselect": (5, (1, 2, 3, 4)), "add_imm": (4, (1, 2))},
    "store": {"store": (3, (1, 2)), "vstore": (3, (1, 2))},
}


@dataclass
class Slot:
    fields: tuple[int, ...]
    operands: list[tuple[int, tuple[int, ...]]]
    read_versions: tuple[tuple[int, ...], ...]


def _fields(engine, slot):
    if not isinstance(slot, (list, tuple)) or not slot or not isinstance(slot[0], str):
        raise ValueError(f"Malformed {engine} slot {slot!r}")
    opcode = slot[0]
    if engine in ("alu", "valu") and opcode in ARITHMETIC:
        size, fields = 4, (1, 2, 3)
    else:
        form = SLOT_FORMS.get(engine, {}).get(opcode)
        if form is None:
            raise ValueError(f"Unsupported straight-line slot {engine}.{opcode}")
        size, fields = form
    if len(slot) != size or any(type(value) is not int for value in slot[1:]):
        raise ValueError(f"Malformed {engine}.{opcode} operands")
    return fields


def _versions(code, limit):
    if not isinstance(code, list) or type(limit) is not int or limit < 0:
        raise ValueError("Expected a bundle list and a nonnegative scratch limit")
    current = [-word - 1 for word in range(limit)]
    intervals = {token: [word, 0, 0] for word, token in enumerate(current)}
    sites_by_tick = []
    serial = 0
    for tick, bundle in enumerate(code):
        if not isinstance(bundle, dict) or any(not isinstance(engine, str) for engine in bundle):
            raise ValueError(f"Malformed bundle {tick}")
        pending, sites = {}, {}
        for engine, instructions in sorted(bundle.items()):
            if engine not in SLOT_LIMITS or not isinstance(instructions, list):
                raise ValueError(f"Unsupported engine or slot list at {tick}/{engine}")
            if len(instructions) > SLOT_LIMITS[engine]:
                raise ValueError(f"Issue capacity exceeded at {tick}/{engine}")
            for index, instruction in enumerate(instructions):
                fields = _fields(engine, instruction)
                writes, reads = slot_effects(engine, instruction)
                for addr, length in (*writes, *reads):
                    if addr < 0 or addr + length > limit:
                        raise ValueError(f"Scratch operand outside limit at {tick}/{engine}/{index}")
                operands, read_versions = [], []
                for addr, length in writes:
                    versions = []
                    for word in range(addr, addr + length):
                        if word in pending:
                            raise ValueError(f"Concurrent scratch write at tick {tick}, word {word}")
                        serial += 1
                        pending[word] = serial
                        intervals[serial] = [word, 2 * tick + 1, 2 * tick + 1]
                        versions.append(serial)
                    operands.append((addr, tuple(versions)))
                for addr, length in reads:
                    versions = tuple(current[addr : addr + length])
                    for v in versions:
                        intervals[v][2] = 2 * tick
                    read_versions.append(versions)
                    operands.append((addr, versions))
                if len(fields) != len(operands):
                    raise ValueError(f"Unknown scratch roles at {tick}/{engine}/{index}")
                sites[engine, index] = Slot(fields, operands, tuple(read_versions))
        for addr, version in pending.items():
            current[addr] = version
        sites_by_tick.append(sites)
    return sites_by_tick, intervals


def _place(sites, intervals, budget):
    parents = {}

    def root(version):
        parents.setdefault(version, version)
        while version != parents[version]:
            parents[version] = parents[parents[version]]
            version = parents[version]
        return version

    # Physical vector lanes keep their relative offsets. Link only the
    # versions that appear together in a concrete machine operand.
    for bundle in sites:
        for slot in bundle.values():
            for _, versions in slot.operands:
                for version in versions:
                    first, other = root(versions[0]), root(version)
                    if first != other:
                        parents[first] = other
    components = defaultdict(list)
    for version in parents:
        components[root(version)].append(version)

    profiles = []
    for versions in components.values():
        start = min(intervals[v][0] for v in versions)
        stop = max(intervals[v][0] for v in versions) + 1
        masks = [0] * (stop - start)
        for version in versions:
            addr, first, last = intervals[version]
            masks[addr - start] |= ((1 << (last - first + 1)) - 1) << first
        profiles.append((start, masks, versions))

    occupancy = [0] * budget
    assigned = {}
    profiles.sort(key=lambda p: (-len(p[1]), -sum(mask.bit_count() for mask in p[1])))
    for start, masks, versions in profiles:
        for base in range(budget - len(masks) + 1):
            if all(not (mask & occupancy[base + i]) for i, mask in enumerate(masks)):
                for i, mask in enumerate(masks):
                    occupancy[base + i] |= mask
                for version in versions:
                    assigned[version] = base + intervals[version][0] - start
                break
        else:
            raise ValueError(f"Greedy placement failed within the {budget}-word scratch budget")
    return assigned


def _digest(code):
    return hashlib.sha256(json.dumps(code, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verify(original, candidate, *, source_words=SCRATCH_SIZE, budget=SCRATCH_SIZE):
    """Independently check opcode, issue order, and every reaching read version."""
    old, _ = _versions(original, source_words)
    new, _ = _versions(candidate, budget)
    if len(old) != len(new):
        raise ValueError("Bundle count changed")
    original_words = candidate_words = changed = checked_reads = 0
    for tick, (source, target) in enumerate(zip(old, new, strict=True)):
        if source.keys() != target.keys():
            raise ValueError(f"Issue slots changed at tick {tick}")
        for (engine, i), a in source.items():
            b = target[engine, i]
            before, after = original[tick][engine][i], candidate[tick][engine][i]
            if (
                a.fields != b.fields
                or len(before) != len(after)
                or any(x != y for j, (x, y) in enumerate(zip(before, after, strict=True)) if j not in a.fields)
            ):
                raise ValueError(f"Instruction semantics changed at {tick}/{engine}/{i}")
            expected = tuple(tuple(max(0, v) for v in group) for group in a.read_versions)
            actual = tuple(tuple(max(0, v) for v in group) for group in b.read_versions)
            if expected != actual:
                raise ValueError(f"Scratch reaching definition changed at {tick}/{engine}/{i}")
            checked_reads += sum(len(group) for group in expected)
            changed += tuple(before) != tuple(after)
            for addr, versions in a.operands:
                original_words = max(original_words, addr + len(versions))
            for addr, versions in b.operands:
                candidate_words = max(candidate_words, addr + len(versions))
    return {
        "version": 1,
        "input_sha256": _digest(original),
        "output_sha256": _digest(candidate),
        "bundle_count": len(old),
        "input_scratch_words": original_words,
        "output_scratch_words": candidate_words,
        "checked_read_lanes": checked_reads,
        "rewritten_slots": changed,
    }


def repack(code, *, source_words=SCRATCH_SIZE, budget=SCRATCH_SIZE):
    """Return the verified recolored tape and a deterministic certificate."""
    if type(budget) is not int or budget < 0:
        raise ValueError("Expected a nonnegative scratch budget")
    sites, intervals = _versions(code, source_words)
    addresses = _place(sites, intervals, budget)
    candidate = []
    for tick, bundle in enumerate(code):
        row = {engine: [list(slot) for slot in slots] for engine, slots in bundle.items()}
        for (engine, i), slot in sites[tick].items():
            for field, (addr, versions) in zip(slot.fields, slot.operands, strict=True):
                row[engine][i][field] += addresses[versions[0]] - addr
        candidate.append(row)
    return candidate, verify(code, candidate, source_words=source_words, budget=budget)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--source-words", type=int, default=SCRATCH_SIZE)
    parser.add_argument("--budget", type=int, default=SCRATCH_SIZE)
    args = parser.parse_args()
    source = json.loads(args.tape.read_text())
    code = source["instrs"] if isinstance(source, dict) else source
    instructions, certificate = repack(code, source_words=args.source_words, budget=args.budget)
    print(json.dumps({"instrs": instructions, "certificate": certificate}))


if __name__ == "__main__":
    main()
