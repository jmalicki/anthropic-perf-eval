"""Audit collisions between generated packet payloads and their eventual stage addresses."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
from functools import cache
from hashlib import sha256
import json
from pathlib import Path

from verification.kernel_dataflow import Terms, ssa_values

MASK = 2**32 - 1


def audit(path):
    source = path.read_bytes()
    schedule = json.loads(source)
    terms = Terms()
    values = ssa_values(schedule, terms).values
    ops = schedule["ssa_ops"]
    groups = {int(k): v for k, v in schedule["vector_group_lanes"].items()}
    producer, users, physical = {}, defaultdict(list), {}
    for i, op in enumerate(ops):
        if op["dest"]:
            producer[int(op["dest"][1:].split("_")[0])] = (i, op["id"])
        for item in op["srcs"]:
            if "VReg" in item:
                v = item["VReg"]["id"]
                users[v].append((op["id"], op["opcode"], item == op["srcs"][0]))
                if v in groups and v not in producer:
                    for lane in groups[v]:
                        users[lane].append((op["id"], "implicit_vector_lane", False))
    by_address = defaultdict(dict)
    for op in schedule["ops"]:
        physical[op["id"]] = op
        for word in op["writes"]:
            if op["cycle"] in by_address[word]:
                raise ValueError("ambiguous physical word version")
            by_address[word][op["cycle"]] = op["id"]

    @cache
    def normalize(t):
        head, *args = terms.defs[t]
        if head == "const":
            return None, args[0]
        if head == "+":
            (x, a), (y, b) = map(normalize, args)
            if x is None or y is None:
                return x if x is not None else y, (a + b) & MASK
        return t, 0

    def address(vreg):
        root, off = normalize(values[vreg][0])
        if root is not None:
            kind, base = terms.defs[root]
            header = terms.const_value(base) if kind == "mem" else None
            if header in (4, 5, 6):
                return ("mem", 5, (off + {4: -2047, 5: 0, 6: 256}[header]) & MASK)
            return (kind, header, off)

    anchors, stores = {}, {}
    for op in ops:
        if op["opcode"] != "vstore":
            continue
        ptr, payload = [item["VReg"]["id"] for item in op["srcs"]]
        form = address(ptr)
        if form is None or form[:2] != ("mem", 5):
            continue
        offset = form[-1]
        if 0 <= offset < 128:
            for lane in (3, 7):
                anchor = groups[payload][lane]
                value = address(anchor)
                assert value is not None and value[:2] == ("mem", 5)
                assert value[-1] == 132 + 12 * ((offset + lane) // 4)
                anchors[value] = (anchor, op["id"])
        elif 128 <= offset < 512:
            stores[form] = (ptr, op["id"])
    assert len(anchors) == 32 and len(stores) == 48
    matched = []
    for value, (anchor, source_store) in sorted(anchors.items()):
        if value not in stores:
            continue
        pointer, target_store = stores[value]
        anchor_order, anchor_id = producer[anchor]
        pointer_order, pointer_id = producer[pointer]
        aop, sop = physical[anchor_id], physical[target_store]
        assert len(aop["writes"]) == 1
        word = aop["writes"][0]
        prev = max(t for t in by_address[word] if t < sop["cycle"])
        matched.append(
            dict(
                offset=value[-1],
                anchor=anchor,
                pointer=pointer,
                anchor_definition=anchor_id,
                pointer_definition=pointer_id,
                source_store=source_store,
                target_store=target_store,
                pointer_removed_by_reusing=anchor == pointer,
                original_use_of_pointer=users[pointer],
                original_use_of_anchor=users[anchor],
                earlier_ssa_anchor=anchor_order < pointer_order,
                anchor_ready=aop["cycle"] < sop["cycle"],
                anchor_resident=by_address[word][prev] == anchor_id,
                anchor_clock=aop["cycle"],
                target_store_clock=sop["cycle"],
            )
        )

    counts = dict(
        digest=sha256(source).hexdigest(),
        matched=len(matched),
        coalesced=sum(r["pointer_removed_by_reusing"] for r in matched),
        candidate_ancestors=sum(r["earlier_ssa_anchor"] for r in matched),
        physically_ready=sum(r["anchor_ready"] for r in matched),
        physically_resident=sum(r["anchor_resident"] for r in matched),
        anchor_consumer_uses=dict(Counter(role for r in matched for _, role, _ in r["original_use_of_anchor"])),
        duplicate_consumer_uses=dict(Counter(role for r in matched for _, role, _ in r["original_use_of_pointer"])),
    )
    return dict(counts=counts, matches=matched)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    result = audit(args.source)
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result["counts"], indent=2))
