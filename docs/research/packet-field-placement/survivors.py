"""Bound direct packet-to-field placement for eight-word loads and full vector readers."""

import argparse
import itertools
import json
from collections import defaultdict
from functools import cache
from pathlib import Path

import numpy as np


def field_caps(clocks):
    """Maximum surviving input lanes per output field, allowing independent field bases."""
    count, width = clocks.shape
    if width != 8:
        raise ValueError("this study uses eight-word vector reads and writes")
    result = np.zeros((count, width), dtype=np.uint8)
    for offset in range(width):
        clashes = np.zeros((width, count), dtype=np.uint8)
        for i, j in itertools.permutations(range(width), 2):
            # Simultaneous unequal writes to overlapping vector ranges also conflict.
            disallowed = clocks[:, i] == clocks[:, j]
            if j - offset <= i < j - offset + width:
                disallowed = disallowed | (clocks[:, i] < clocks[:, j])
            clashes[i] |= disallowed.astype(np.uint8) << j
            clashes[j] |= disallowed.astype(np.uint8) << i

        allowed = np.empty((1 << width, count), dtype=bool)
        allowed[0] = True
        for mask in range(1, 1 << width):
            rest = mask & (mask - 1)
            lane = (mask ^ rest).bit_length() - 1
            allowed[mask] = allowed[rest] & ((clashes[lane] & rest) == 0)
            np.maximum(result[:, offset], allowed[mask] * mask.bit_count(), out=result[:, offset], casting="unsafe")
    return result


def source_sites(ssa):
    """Recover packet/field incidence and verify the common barrier via predicate dataflow."""
    ops = ssa["ssa_ops"]
    lanes = {int(k): v for k, v in ssa["vector_group_lanes"].items()}
    parts = {word: (v, i) for v, group in lanes.items() for i, word in enumerate(group)}

    def dest(op):
        return int(op["dest"][1:].split("_")[0])

    def operands(op):
        return [arg["VReg"]["id"] for arg in op["srcs"] if "VReg" in arg]

    defs = {dest(op): op for op in ops if op.get("dest")}
    readers = defaultdict(list)
    for op in ops:
        for operand in operands(op):
            readers[operand].append(op)

    @cache
    def packet_ancestors(word):
        op = defs.get(word)
        if op is None and word in parts:
            op = defs.get(parts[word][0])
        if op is None:
            return frozenset().union(*(packet_ancestors(k) for k in lanes.get(word, []) if k != word))
        if op["opcode"] == "vload" and (op.get("source_info") or {}).get("round") == 13:
            return frozenset({dest(op)})
        return frozenset().union(*(packet_ancestors(x) for x in operands(op)))

    groups = defaultdict(dict)
    for op in ops:
        meta = op.get("source_info") or {}
        if op["opcode"] != "+" or (meta.get("round"), meta.get("phase")) != (13, "tree_access"):
            continue
        value, zero = operands(op)
        field, lane = parts[dest(op)]
        packet, offset = parts[value]
        (consumer,) = readers[field]
        if zero != 0 or defs[packet]["opcode"] != "vload" or consumer["opcode"] != "select_choice":
            raise ValueError("unexpected field producer or consumer")
        pred = operands(consumer)[0]
        group = groups[meta["group"]]
        if (lane, offset) in group:
            raise ValueError("duplicate field definition")
        group[lane, offset] = packet, pred
    if not groups:
        raise ValueError("no packet field sites")
    sites = []
    for group in groups.values():
        offsets = sorted({f for _, f in group})
        if len(offsets) != 6 or len(group) != 48:
            raise ValueError("expected a complete eight-lane by six-field transpose")
        packets = [group[i, offsets[0]][0] for i in range(8)]
        if len(set(packets)) != 8 or any(packet != packets[i] for (i, _), (packet, _) in group.items()):
            raise ValueError("inconsistent packet identity")
        preds = {pred for _, pred in group.values()}
        if any(not set(packets) <= packet_ancestors(pred) for pred in preds):
            raise ValueError("a vector predicate may precede completion of the eight loads")
        sites.append(([defs[p]["cycle"] for p in packets], offsets))
    return sites


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssa", type=Path)
    args = parser.parse_args()
    sites = source_sites(json.loads(args.ssa.read_text()))
    clocks = np.array([row[0] for row in sites])
    placed = field_caps(clocks)
    orders = np.array(list(itertools.permutations(range(8))), dtype=np.uint8)
    unrestricted = field_caps(orders)
    print("groups", len(sites))
    print("source clocks and fields", sum(int(placed[i, f].sum()) for i, (_, f) in enumerate(sites)))
    print("source clocks, free fields", int(np.sort(placed, axis=1)[:, -6:].sum()))
    print("free clocks, source fields", sum(int(unrestricted[:, f].sum(axis=1).max()) for _, f in sites))
    print("free clocks and fields", len(sites) * int(np.sort(unrestricted, axis=1)[:, -6:].sum(axis=1).max()))


if __name__ == "__main__":
    main()
