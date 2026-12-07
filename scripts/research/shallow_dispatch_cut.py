"""Audit the exclusive data-use cut for the shared shallow-dispatch experiment."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path


def audit(graph, replace_next_address):
    ops = {op["id"]: op for op in graph["ssa_ops"] if op["cycle"] >= 0}
    definitions = {int(op["dest"][1:].split("_")[0]): i for i, op in ops.items() if op.get("dest")}
    lanes = {int(k): v for k, v in graph["vector_group_lanes"].items()}
    owner = {lane: vector for vector, words in lanes.items() for lane in words}
    scratch = {int(k.split("id: ")[1].split(",")[0]): v for k, v in graph["vreg_to_addr"].items()}
    physical = {op["id"]: op for op in graph["ops"]}

    def defs(value):
        if value in definitions:
            return {definitions[value]}
        vector = owner.get(value)
        if vector in definitions:
            return {definitions[vector]}
        return {definitions[lane] for lane in lanes.get(value, []) if lane in definitions}

    def sources(op):
        return [s["VReg"]["id"] for s in op.get("srcs", []) if "VReg" in s]

    packet_pairs = set()
    attributed = Counter()
    for op in ops.values():
        if op["opcode"] != "demanded_packet_select":
            continue
        packets = sources(op)[1:]
        parity = op["srcs"][-1]["Imm"]
        assert len(set(packets)) == 4
        name, _, _, on, off = physical[op["id"]]["slot"]
        assert name == "vselect"
        for position, packet in enumerate(packets):
            assert ops[definitions[packet]]["opcode"] == "vload"
            offset = 2 * position + parity
            assert sorted((int(on) + offset, int(off) + offset)) == [scratch[packet], scratch[packet] + 1]
            packet_pairs.add(packet)
            attributed[(op["source_info"]["round"], parity)] += 1

    next_addresses = set()
    if replace_next_address:
        for op in ops.values():
            site = op.get("source_info") or {}
            if site.get("phase") == "tree_access" and site.get("round") == 5 and op["opcode"] == "vload":
                next_addresses.update(defs(sources(op)[0]))
        assert len(next_addresses) == 32
        assert all(ops[x]["opcode"] == "multiply_add" for x in next_addresses)
    consumers = defaultdict(set)
    dependencies = defaultdict(set)
    candidates = set()
    replaced = 0
    for i, op in ops.items():
        site = op.get("source_info") or {}
        for port, value in enumerate(sources(op)):
            producers = defs(value)
            if i in next_addresses:
                candidates.update(producers)
                continue
            if (
                port == 0
                and op["opcode"] == "^"
                and site.get("phase") == "tree_access"
                and site.get("round") in (3, 4, 14, 15)
            ):
                assert len(producers) == 1 and ops[next(iter(producers))]["opcode"] in (
                    "vload",
                    "demanded_packet_select",
                )
                candidates.update(producers)
                replaced += 1
                continue
            for producer in producers:
                consumers[producer].add(i)
            dependencies[i].update(producers)
    assert replaced == 1024
    dead = set()
    while candidates:
        newly_dead = {i for i in candidates if not (consumers[i] - dead) and i not in dead}
        if not newly_dead:
            break
        dead.update(newly_dead)
        candidates = {p for i in newly_dead for p in dependencies[i]} | (candidates - newly_dead)
    return {
        "node_operands_replaced": replaced,
        "distinct_single_packet_pairs": len(packet_pairs),
        "live_pairs_by_round_and_parity": {f"{r}/{p}": v for (r, p), v in sorted(attributed.items())},
        "retired_ssa": dict(Counter(ops[i]["opcode"] for i in dead)),
        "retired_masks_by_round": dict(
            Counter((ops[i].get("source_info") or {}).get("round") for i in dead if ops[i]["opcode"] == "&")
        ),
        "retired_fmas_by_round": dict(
            Counter((ops[i].get("source_info") or {}).get("round") for i in dead if ops[i]["opcode"] == "multiply_add")
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("placed_ssa", type=Path)
    args = parser.parse_args()
    graph = json.loads(args.placed_ssa.read_text())
    print(
        json.dumps(
            {"preserve_r5": audit(graph, False), "replace_r5_address_inputs": audit(graph, True)},
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
