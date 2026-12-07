"""Propose a same-issue XOR rotation over exact reaching scratch versions."""

from collections import defaultdict
from dataclasses import dataclass


@dataclass(frozen=True)
class Rotation:
    outer: tuple[int, str, int]
    mask_position: int
    shifts: tuple[int, ...]
    inner: tuple[tuple[int, str, int, int, int, int], ...]


def rotations(program, sites):
    records = {(t, e, i): rec for t, group in enumerate(sites) for (e, i), rec in group.items()}
    opcodes = {key: program[key[0]][key[1]][key[2]][0] for key in records}
    writers, readers = {}, defaultdict(set)
    for key, record in records.items():
        start = 0 if key[1] == "store" else 1
        if start:
            for lane, token in enumerate(record.operands[0][1]):
                writers[token] = key, lane
        for _, versions in record.operands[start:]:
            for token in versions:
                readers[token].add(key)

    def definition(token):
        if token in writers:
            key, _ = writers[token]
            return opcodes[key]
        return None

    candidates = []
    for outer, record in records.items():
        if outer[1] not in ("alu", "valu") or opcodes[outer] != "^":
            continue
        for inner_pos, mask_pos in ((1, 2), (2, 1)):
            selected, shifts = [], []
            for token, mask in zip(record.operands[inner_pos][1], record.operands[mask_pos][1], strict=True):
                if (
                    definition(token) != "^"
                    or definition(mask) not in ("const", "vbroadcast")
                    or readers[token] != {outer}
                ):
                    break
                inner, lane = writers[token]
                if definition(mask) == "vbroadcast":
                    mask_producer, _ = writers[mask]
                    if definition(records[mask_producer].operands[1][1][0]) != "const":
                        break
                inner_record = records[inner]
                a, b = (inner_record.operands[x][1][lane] for x in (1, 2))
                if definition(a) == ">>":
                    a, b, shift_pos = b, a, 1
                else:
                    shift_pos = 2
                if definition(b) != ">>":
                    break
                shift, shift_lane = writers[b]
                if records[shift].operands[1][1][shift_lane] != a:
                    break
                selected.append((*inner, shift_pos, lane, mask))
                shifts.append(b)
            else:
                candidates.append(Rotation(outer, mask_pos, tuple(shifts), tuple(selected)))
                break

    # An inner vector may be consumed by multiple outer scalar XORs. Its
    # whole pack is safe to rotate only while every lane participates.
    keep = list(candidates)
    while True:
        lanes = defaultdict(set)
        for proposal in keep:
            for t, e, i, pos, lane, _ in proposal.inner:
                lanes[t, e, i].add((pos, lane))
        unsafe = {
            k
            for k, values in lanes.items()
            if len({pos for pos, _ in values}) != 1 or len(values) != len(records[k].operands[0][1])
        }
        selected = [p for p in keep if not any(term[:3] in unsafe for term in p.inner)]
        if len(selected) == len(keep):
            break
        keep = selected
    overlap = {p.outer for p in keep} & {term[:3] for p in keep for term in p.inner}
    if overlap:
        raise ValueError("nested XOR rotations require nonoverlapping alternatives")
    return keep


def rotate(sites, proposals):
    replacements = defaultdict(dict)
    for proposal in proposals:
        replacements[(*proposal.outer, proposal.mask_position)].update(enumerate(proposal.shifts))
        for t, e, i, position, lane, token in proposal.inner:
            replacements[t, e, i, position][lane] = token
    for (t, e, i, position), lane_map in replacements.items():
        site = sites[t][e, i]
        base, tokens = site.operands[position]
        if set(lane_map) != set(range(len(tokens))):
            raise ValueError("partially rewritten XOR operand")
        site.operands[position] = base, tuple(lane_map[i] for i in range(len(tokens)))
    return {
        "outer_slots": len(proposals),
        "lanes": sum(len(p.shifts) for p in proposals),
    }
