"""Trace the early roots used by the public 861 terminal dispatch."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from scripts.research.public_d5_d9_cone import PINS, trace
from scripts.research.two_region_dispatch import variants


def roots(code, seed, cases):
    graph = {}
    trace(code, 861, seed, capture=graph)
    parents, opcodes = graph["parents"], graph["slots"]
    tree = graph["memory"][4]
    groups, sources, raw_slots, masks = set(), set(), set(), set()
    for token, ((round_, item), source, _, _) in graph["mix_operands"].items():
        pc = graph["pcs"][token[0]]
        if round_ != 14 or token[1:3] not in cases.get(pc, {}):
            continue
        index = graph["reference"][round_, item, "idx"]
        raw = [p for p in parents[source] if p in graph["load_address"] and graph["load_address"][p][0] == tree + index]
        if opcodes[source[:3]][0] != "^" or len(raw) != 1 or not 7 <= index < 15:
            raise ValueError("case root did not use its original encoded tree operand")
        mask = set(parents[source]) - set(raw)
        if len(mask) != 1 or opcodes[raw[0][:3]][0] != "vload" or graph["load_address"][raw[0]][4] is not None:
            raise ValueError("root does not use an immutable raw vector load plus one XOR mask")
        masks.update(p[:3] for p in mask)
        raw_slots.add(raw[0][:3])
        sources.add(source[:3])
        groups.add(item)
    if groups != set(range(224, 256)) or (len(sources), len(raw_slots), len(masks)) != (8, 1, 1):
        raise ValueError("terminal source census differs")
    return {
        "seed": seed,
        "items": len(groups),
        "root_xors": sorted(sources),
        "raw_load": sorted(raw_slots),
        "mask_producer": sorted(masks),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("public861", type=Path)
    parser.add_argument("--seeds", type=int, nargs="+", default=(123, 9241))
    args = parser.parse_args()
    code = json.loads(args.public861.read_bytes())["instrs"]
    if sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest() != PINS[861]:
        raise ValueError("wrong public donor")
    cases = variants(code)
    print(json.dumps([roots(code, seed, cases) for seed in args.seeds], indent=2))


if __name__ == "__main__":
    main()
