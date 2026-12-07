"""Certify a STORE service window on the mandatory DAG of one placed native SSA export."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from cpsat_lab.choice_windows import _best_window
from problem import SLOT_LIMITS


def service(source, memory_kinds, *, local=False, window=None):
    ops = sorted(source["ssa_ops"], key=lambda op: op["id"])
    ids = {op["id"]: i for i, op in enumerate(ops)}
    if len(ids) != len(ops):
        raise ValueError("duplicate SSA op")
    groups = [op.get("region", {}).get("group") for op in ops]
    first = [0] * len(ops)
    last = [0] * len(ops)
    edges = []
    stores = {}
    for i, op in enumerate(ops):
        conditional = set(op.get("fma_only_deps", ())) | set(op.get("vselect_only_deps", ()))
        incoming = dict.fromkeys(set(op["dep_ids"]) - conditional, 1)
        for dep in op.get("mem_deps", ()):
            if dep["kind"] in memory_kinds:
                j = dep["source"]
                lag = dep["latency"]
                if type(lag) is not int or lag < 0:
                    raise ValueError("invalid memory lag")
                incoming[j] = max(incoming.get(j, 0), lag)
        for producer, lag in incoming.items():
            if producer not in ids:
                continue
            j = ids[producer]
            if j >= i:
                raise ValueError("non-topological input")
            if local and (groups[i] is None or groups[i] != groups[j]):
                continue
            edges.append((j, i, lag))
            first[i] = max(first[i], first[j] + lag)
        if op["engine"] == "store":
            if op["opcode"] not in {"store", "vstore"}:
                raise ValueError("unsupported store")
            stores[op["id"]] = op["opcode"]
    issued = {op["id"]: op["opcode"] for op in source["ops"] if op["engine"] == "store"}
    if stores != issued or len(stores) != sum(op["engine"] == "store" for op in source["ops"]):
        raise ValueError("compulsory STORE issues differ from the placed body")
    for j, i, lag in reversed(edges):
        last[j] = max(last[j], last[i] + lag)
    if not stores:
        raise ValueError("no compulsory STOREs")
    clocks = [(first[ids[j]], last[ids[j]] + 1) for j in stores]
    floor, count, release, tail = _best_window(clocks, SLOT_LIMITS["store"])
    if window is not None:
        release, trailing = window
        if release < 0 or trailing < 0:
            raise ValueError("negative window")
        tail = trailing + 1
        count = sum(r >= release and t >= tail for r, t in clocks)
        floor = release + trailing + (count + SLOT_LIMITS["store"] - 1) // SLOT_LIMITS["store"] if count else 0
    by_round = Counter()
    by_group = Counter()
    for j, (r, t) in zip(stores, clocks, strict=True):
        if r >= release and t >= tail:
            op = ops[ids[j]]
            by_round[str(op["source_info"]["round"])] += 1
            by_group[str(groups[ids[j]])] += 1
    # Dates are used only to independently check this export is a witness.
    for j, i, lag in edges:
        if ops[j]["cycle"] + lag > ops[i]["cycle"]:
            raise ValueError("placed schedule violates its declared dependency")
    for j in stores:
        i = ids[j]
        if not first[i] <= ops[i]["cycle"] < source["total_cycles"] - last[i]:
            raise ValueError("placed STORE is outside its derived window")
    return dict(floor=floor, release=release, trailing=tail - 1, count=count, by_round=by_round, by_group=by_group)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", type=Path, nargs="+")
    args = parser.parse_args()
    for path in args.sources:
        raw = path.read_bytes()
        source = json.loads(raw)
        memory = {"raw", "war", "waw"}
        report = {
            "source": path.parent.name,
            "sha256": sha256(raw).hexdigest(),
            "cycles": source["total_cycles"],
            "data": service(source, set()),
            "read_after_write": service(source, {"raw"}),
            "all": service(source, memory),
            "local": service(source, memory, local=True),
            "local_raw": service(source, {"raw"}, local=True),
        }
        print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
