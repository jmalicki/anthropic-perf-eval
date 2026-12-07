"""Trace literal pointer sharing in a native compact four-cursor SSA export."""

import argparse
import hashlib
import json
from pathlib import Path


def sources(op):
    return [arg["VReg"]["id"] for arg in op["srcs"] if "VReg" in arg]


def trace(path):
    data = path.read_bytes()
    graph = json.loads(data)
    ops = graph["ssa_ops"]
    groups = graph["vector_group_lanes"]
    hits = []
    for op in ops:
        region = op.get("region") or {}
        if op["opcode"] != "vload" or region.get("round") != 7:
            continue
        vector = op["dest"][1:-2]
        lanes = set(groups.get(vector, []))
        uses = [other for other in ops if (other.get("region") or {}).get("group") == region["group"]]
        reads = [
            u["id"]
            for u in uses
            if (u.get("region") or {}).get("round") == 7 and u["opcode"] == "vload" and lanes.intersection(sources(u))
        ]
        later = [u["id"] for u in uses if (u.get("region") or {}).get("round") == 9 and int(vector) in sources(u)]
        if reads and later:
            assert len(reads) == 8
            hits.append(dict(group=region["group"], reload=op["id"], reads=reads, later=later))
    setup = [op for op in ops if op["opcode"] == "vstore" and "region" not in op]
    # Dense records cover 8*3, 32*7 and 128*3 words respectively.
    prefix = setup[: 3 + 28 + 48]
    assert len(prefix) == 79
    addresses = {sources(op)[0]: op["id"] for op in prefix[31:]}
    shared = [
        (op["id"], lane, addresses[word])
        for op in prefix[3:31]
        for lane, word in enumerate(groups[str(sources(op)[1])])
        if word in addresses
    ]
    return {"sha256": hashlib.sha256(data).hexdigest(), "reloads": hits, "shared_setup": shared}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssa", type=Path)
    print(json.dumps(trace(parser.parse_args().ssa), indent=2))
