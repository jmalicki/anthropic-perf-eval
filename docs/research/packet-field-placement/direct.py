"""Rebuild the saved direct placement from the pinned tape, native SSA and per-group assignments."""

import argparse
import ast
import gzip
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from output import write_new

from scripts.research.scratch_version_layout import ScratchLayout, allocate, verify_versions
from scripts.research.scratch_zero_uses import reads_writes

SOURCE = "ba970a854f1138525cd64679993c85ff7cefab54b850eb6954a7cb5222922ed2"
WITNESS = "448f291b08182e0fef530fb448577970e12ff96d66e2cb09b9371785e6c07163"


def rewrite(ssa, kernel, layouts):
    ops = ssa["ssa_ops"]
    lanes = {int(k): words for k, words in ssa["vector_group_lanes"].items()}
    parts = {word: (vector, i) for vector, words in lanes.items() for i, word in enumerate(words)}
    defs = {int(op["dest"][1:].split("_")[0]): op for op in ops if op.get("dest")}
    readers = defaultdict(list)
    for op in ops:
        if op["cycle"] >= 0:
            for operand in op["srcs"]:
                if "VReg" in operand:
                    readers[operand["VReg"]["id"]].append(op)
    phys = {p["id"]: p for p in ssa["ops"]}
    edits = {}
    removed = set()
    copies = set()
    tape = kernel["instrs"]

    def edit(op):
        p = phys[op["id"]]
        slot = (p["slot"][0], *map(int, p["slot"][1:]))
        key = (p["cycle"], p["engine"], slot)
        return key, edits.setdefault(key, list(slot))

    def redirect_readers(word, address):
        for reader in readers[word]:
            _, slot = edit(reader)
            for index, operand in enumerate(reader["srcs"], 2):
                if operand.get("VReg", {}).get("id") == word:
                    slot[index] = address

    free = 1 + max(
        w
        for bundle in tape
        for e, slots in bundle.items()
        for slot in slots
        for port in reads_writes(e, slot)
        for w in port
    )
    for group, layout in sorted(layouts.items(), key=lambda pair: int(pair[0])):
        positions = {ast.literal_eval(k): v + free for k, v in layout["bases"].items()}
        free += max(layout["bases"].values()) + 8
        selected = set(map(tuple, layout["selected"]))
        seen = set()
        for dest, op in defs.items():
            meta = op.get("source_info") or {}
            if (meta.get("round"), meta.get("group"), meta.get("phase"), op["opcode"]) != (
                13,
                int(group),
                "tree_access",
                "+",
            ):
                continue
            src, zero = [arg["VReg"]["id"] for arg in op["srcs"]]
            vector, lane = parts[dest]
            packet, field = parts[src]
            if zero != 0 or defs[packet]["opcode"] != "vload":
                raise ValueError("unexpected packet copy")
            seen.add((lane, field))
            packet_base = positions["p", lane]
            field_base = positions["a", field]
            _, load = edit(defs[packet])
            load[1] = packet_base
            for j, word in enumerate(lanes[packet]):
                redirect_readers(word, packet_base + j)
            key, move = edit(op)
            copies.add(key)
            move[1] = field_base + lane
            if (lane, field) in selected:
                if move[1] != move[2]:
                    raise ValueError("selected field has a distinct address")
                removed.add(key)
            redirect_readers(vector, field_base)
        if len(seen) != 48 or not selected <= seen:
            raise ValueError("incomplete packet group")

    virtual = []
    for tick, bundle in enumerate(tape):
        result = {}
        for e, slots in bundle.items():
            out = []
            for slot in slots:
                key = (tick, e, tuple(slot))
                if key not in removed:
                    out.append(edits.get(key, slot))
            if out:
                result[e] = out
        virtual.append(result)
    if len(removed) != 130 or len(copies) != 1536:
        raise ValueError("unexpected copy count")
    layout = ScratchLayout(virtual, free)
    assignment = allocate(layout, 1536, repack_one=True)
    physical = layout.lower(assignment)
    print("verified recolored scratch reads", verify_versions(virtual, physical, free, 1536))
    return kernel | {"instrs": physical}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssa", type=Path)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    raw = args.kernel.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SOURCE:
        raise ValueError("expected the pinned shallow-last address-select generator")
    with gzip.open(Path(__file__).with_name("physical-layouts.json.gz"), "rt") as stream:
        layouts = json.load(stream)
    result = rewrite(json.loads(args.ssa.read_text()), json.loads(raw), layouts)
    encoded = json.dumps(result).encode()
    if hashlib.sha256(encoded).hexdigest() != WITNESS:
        raise ValueError("output differs from the graded witness")
    write_new(args.output, encoded)


if __name__ == "__main__":
    main()
