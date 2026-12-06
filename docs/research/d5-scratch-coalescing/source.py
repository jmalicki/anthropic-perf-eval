"""Extract D5 packet uses and a full-width barrier from the ordinary SSA export."""

import argparse
from collections import defaultdict
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path

SSA_SHA256 = "84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b"
WIDTH = 8
ELEMENTWISE = {"+", "-", "*", "&", "|", "^", "<<", ">>", "<", "==", "multiply_add", "vselect"}


def var(src):
    if "VReg" in src:
        r = src["VReg"]
        return r["id"], r["width"]


def dest(op):
    if op.get("dest"):
        i, kind = op["dest"][1:].split("_")
        return int(i), {"s": "scalar", "v": "vector"}[kind]


def check(ok, message):
    if not ok:
        raise ValueError(message)


def extract(raw):
    check(sha256(raw).hexdigest() == SSA_SHA256, "different expanded SSA")
    src = json.loads(raw)
    ops = src["ssa_ops"]
    defs = {dest(op): op for op in ops if dest(op)}
    by_id = {op["id"]: op for op in ops}
    physical = defaultdict(list)
    for op in src["ops"]:
        physical[op["id"]].append(op)

    def physical_slot(op, opcode):
        (row,) = physical[op["id"]]
        check(row["opcode"] == opcode and row["cycle"] == op["cycle"], "physical binding differs")
        op_name, *words = row["slot"]
        check(op_name == opcode, "physical instruction differs")
        return list(map(int, words))

    check(len(defs) == sum(bool(dest(op)) for op in ops), "redefined registers")
    groups = {int(k): xs for k, xs in src["vector_group_lanes"].items() if len(xs) == WIDTH}
    aliases = {scalar: (reg, lane) for reg, xs in groups.items() for lane, scalar in enumerate(xs)}
    check(len(aliases) == WIDTH * len(groups), "ambiguous vector alias")
    users = defaultdict(list)
    selectors = defaultdict(dict)
    for op in ops:
        for arg in op["srcs"]:
            r = var(arg)
            if r is not None:
                users[r].append(op)
        info = op["source_info"]
        if op["opcode"] == "demanded_packet_select" and info["round"] == 6:
            side = op["srcs"][-1]["Imm"]
            check(side in (0, 1) and side not in selectors[info["group"]], "unexpected D6 selector")
            selectors[info["group"]][side] = op
    check(set(selectors) == set(range(32)), "D6 group inventory differs")

    found = []
    for group, side in sorted(selectors.items()):
        check(set(side) == {0, 1}, "need both demanded halves")
        sels = [side[0], side[1]]
        pred = var(sels[0]["srcs"][0])
        check(pred == var(sels[1]["srcs"][0]) and pred[1] == "vector", "predicates differ")
        loads = [None] * WIDTH
        for parity, sel in enumerate(sels):
            check(len(sel["srcs"]) == 6, "malformed demanded select")
            for i, arg in enumerate(sel["srcs"][1:5]):
                load = defs[var(arg)]
                meta = load["source_info"]
                check(
                    load["opcode"] == "vload" and meta["round"] == 5 and meta["group"] == group, "packet source differs"
                )
                loads[parity + 2 * i] = load
        packet_ids = {op["id"] for op in loads}
        check(len(packet_ids) == WIDTH, "packet reused between input lanes")
        for parity, sel in enumerate(sels):
            _, _, left, right = physical_slot(sel, "vselect")
            for lane in range(parity, WIDTH, 2):
                packet_base, _ = physical_slot(loads[lane], "vload")
                check(
                    left + lane == packet_base and right + lane == packet_base + 1,
                    "physical half-select's payload offsets differ",
                )

        @lru_cache(None)
        def lineage(reg, lane):
            i, width = reg
            op = defs.get(reg)
            if op is None:
                if width == "scalar" and i in aliases:
                    parent, offset = aliases[i]
                    return lineage((parent, "vector"), offset)
                if width == "vector" and i in groups:
                    return lineage((groups[i][lane], "scalar"), 0)
                return frozenset(), frozenset()
            if op["id"] in packet_ids:
                return frozenset({(op["id"], lane)}), frozenset()
            if op["opcode"] not in ELEMENTWISE:
                return frozenset(), frozenset()
            fields, barriers = set(), set()
            if op["opcode"] == "multiply_add" and op["engine"] == "valu":
                check(str(op["id"]) not in src["shifted_alu_cycles"], "affine barrier scalarized")
                barriers.add(op["id"])
            for operand in op["srcs"]:
                r = var(operand)
                if r is None:
                    continue
                old, shared = lineage(r, lane if r[1] == "vector" else 0)
                fields.update(old)
                barriers.update(shared)
            return frozenset(fields), frozenset(barriers)

        parents = [lineage(pred, lane) for lane in range(WIDTH)]
        check(all((loads[i]["id"], 2) in p for i, (p, _) in enumerate(parents)), "predicate lost the D5 root lane")
        shared = set.intersection(*(set(s) for _, s in parents))
        complete = [
            id_
            for id_ in shared
            if {load for lane in range(WIDTH) for load, _ in lineage(dest(by_id[id_]), lane)[0]} >= packet_ids
            and by_id[id_]["source_info"]["round"] == 5
        ]
        check(complete, "each predicate lane needs a common full-vector writer after all packets")
        roots = []
        for load in loads:
            packet = dest(load)[0]
            root = users[groups[packet][2], "scalar"]
            check(
                len(root) == 1 and root[0]["engine"] == "alu" and root[0]["opcode"] == "^", "packet root reader differs"
            )
            check(not any(users[r, "scalar"] for r in groups[packet][3:]), "packet padding has a semantic reader")
            packet_base, _ = physical_slot(load, "vload")
            _, a, b = physical_slot(root[0], "^")
            check(packet_base + 2 in (a, b), "physical root does not read its source slot")
            roots.append(root[0])
        times = [load["cycle"] for load in loads]
        select_times = [sel["cycle"] for sel in sels]
        high = defs[pred]["cycle"]
        check(max(times) < high < min(select_times), "ordinary calendar lacks a common post-load cut")
        first = min(times)
        found.append(
            {
                "group": group,
                "packets": [o["id"] for o in loads],
                "half_selects": [o["id"] for o in sels],
                "predicate_writer": defs[pred]["id"],
                "common_full_vector_barrier": min(complete),
                "original_first_bundle": first,
                "loads": [t - first for t in times],
                "root_reads": [o["cycle"] - first for o in roots],
                "predicate": high - first,
                "child_reads": [t - first for t in select_times],
            }
        )

    return {"source_sha256": SSA_SHA256, "packet_count": WIDTH, "payload_offsets": [0, 1, 2], "groups": found}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssa", type=Path)
    args = parser.parse_args()
    print(json.dumps(extract(args.ssa.read_bytes()), indent=2))


if __name__ == "__main__":
    main()
