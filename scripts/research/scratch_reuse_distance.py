"""Rehome complete vector definitions to increase time between scratch-word uses."""

from __future__ import annotations

import argparse
import copy
import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from problem import SCRATCH_SIZE, VLEN
from scripts.inspect_schedule import slot_effects
from scripts.research.scratch_order_cut import decode, tape_key


@dataclass
class Issue:
    tick: int
    engine: str
    slot_number: int
    slot: list
    dest: int
    width: int


def trace(code, *, scratch_size=SCRATCH_SIZE):
    # A version is (issue index, destination lane). Negative issue represents
    # the initial word, which may remain observable through its last read.
    latest = [(-1, word) for word in range(scratch_size)]
    issues, operands, mixed = [], [], set()
    uses, last_read = defaultdict(list), defaultdict(dict)
    for tick, bundle in enumerate(code):
        written = {}
        for engine, slots in sorted(bundle.items()):
            for number, slot in enumerate(slots):
                op = len(issues)
                writes, reads = slot_effects(engine, slot)
                if len(writes) > 1:
                    raise ValueError("multiple destination ranges")
                dest, width = writes[0] if writes else (0, 0)
                issues.append(Issue(tick, engine, number, slot, dest, width))
                for base, n in writes + reads:
                    if base < 0 or base + n > scratch_size:
                        raise ValueError("scratch operand out of bounds")
                for lane in range(width):
                    word = dest + lane
                    if word in written:
                        raise ValueError(f"ambiguous scratch writers at tick {tick}")
                    written[word] = (op, lane)
                    last_read[op][lane] = 2 * tick + 1
                for arg, (base, n) in enumerate(reads):
                    refs = tuple(latest[base : base + n])
                    operands.append(refs)
                    defs = {writer for writer, _ in refs}
                    for writer, lane in refs:
                        last_read[writer][lane] = 2 * tick
                    if len(defs) > 1:
                        mixed.update(defs)
                    elif refs[0][0] >= 0:
                        writer, first_lane = refs[0]
                        uses[writer].append((op, arg, first_lane))
        for word, version in written.items():
            latest[word] = version
    return issues, uses, last_read, mixed, operands


def clearance(base, occupied, spans, birth, earlier, max_gap):
    if any(occupied[base + j] & span for j, span in enumerate(spans)):
        return None
    left = right = max_gap
    for j, span in enumerate(spans):
        bits = occupied[base + j]
        left = min(left, birth - (bits & earlier).bit_length())
        later = bits >> span.bit_length()
        if later:
            right = min(right, (later & -later).bit_length() - 1)
    return min(left, right), left + right


def rename(kernel: dict, word_limit: int | None = None):
    code = kernel["instrs"]
    decode(code)  # Verify supported straight-line opcodes, issue width and collisions.
    issues, uses, last_read, mixed, operands = trace(code)
    high = max(
        (base + n for op in issues for ranges in slot_effects(op.engine, op.slot) for base, n in ranges), default=0
    )
    limit = high if word_limit is None else word_limit
    if not high <= limit <= SCRATCH_SIZE:
        raise ValueError("word limit must accommodate the incumbent on this machine")
    occupied = [0] * limit
    for word, last in last_read[-1].items():
        occupied[word] = (1 << (last + 1)) - 1
    lifetimes = {}
    for i, op in enumerate(issues):
        birth = 2 * op.tick + 1
        spans = []
        for lane in range(op.width):
            end = last_read[i][lane]
            span = ((1 << (end - birth + 1)) - 1) << birth
            word = op.dest + lane
            if occupied[word] & span:
                raise ValueError("overlapping incumbent versions")
            occupied[word] |= span
            spans.append(span)
        if op.width == VLEN and i not in mixed:
            lifetimes[i] = (birth, spans)

    output = copy.deepcopy(kernel)
    result = output["instrs"]
    moves = 0
    for i, (birth, spans) in lifetimes.items():
        op = issues[i]
        for lane, span in enumerate(spans):
            occupied[op.dest + lane] ^= span
        earlier = (1 << birth) - 1

        chosen = op.dest
        best = clearance(chosen, occupied, spans, birth, earlier, 2 * len(code))
        # Keep the original alignment to bound the candidate pool. The incumbent
        # always participates and wins ties independently of enumeration order.
        for base in range(op.dest % VLEN, limit - VLEN + 1, VLEN):
            value = clearance(base, occupied, spans, birth, earlier, 2 * len(code))
            if value is None or value <= best:
                continue
            if any(issues[u].slot[0] == "load_offset" and base + lane < issues[u].slot[3] for u, _, lane in uses[i]):
                continue
            best, chosen = value, base
        for lane, span in enumerate(spans):
            occupied[chosen + lane] |= span
        if chosen == op.dest:
            continue
        moves += 1
        result[op.tick][op.engine][op.slot_number][1] = chosen
        for consumer, arg, lane in uses[i]:
            other = issues[consumer]
            field = (1 if other.engine == "store" else 2) + arg
            offset = other.slot[3] if other.slot[0] == "load_offset" else 0
            result[other.tick][other.engine][other.slot_number][field] = chosen + lane - offset

    if trace(result)[-1] != operands:
        raise ValueError("recolor changed a physical operand's reaching word definition")
    return output, {
        "moves": moves,
        "eligible_vectors": len(lifetimes),
        "operand_ranges": len(operands),
        "word_limit": limit,
        "instrs_sha256": tape_key(result),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("kernel", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--word-limit", type=int, help="defaults to the original highest addressed word plus one")
    a = p.parse_args()
    output, stats = rename(json.loads(a.kernel.read_bytes()), a.word_limit)
    a.out.write_text(json.dumps(output, separators=(",", ":")))
    print(json.dumps(stats))


if __name__ == "__main__":
    main()
