"""Per-group shape of a schedule: when each group starts, finishes each round, and finishes.

The greedy's wavefront settings (stagger, groups in flight) decide this shape; in a CP-SAT model it
is implied by the op start times. Comparing two schedules of the same op graph shows which shape
decisions separate them.

Usage: python3 scripts/research/group_shape.py A.ssa.json [B.ssa.json ...]
"""

import json
import sys
from collections import defaultdict


def shape(path):
    d = json.load(open(path))
    g = defaultdict(lambda: defaultdict(list))
    for op in d["ssa_ops"]:
        si = op.get("source_info") or {}
        if si.get("group") is None or op.get("cycle") is None:
            continue
        g[si["group"]][si.get("round")].append(op["cycle"])
    return d["total_cycles"], g


for p in sys.argv[1:]:
    T, g = shape(p)
    print(f"== {p.split('/')[-1]}  ({T} cycles)")
    print("grp  start  end   end-of-round r0 r3 r7 r11 r15")
    for grp in sorted(g):
        rs = g[grp]
        allc = [c for r in rs.values() for c in r]
        ends = [max(rs[r]) if r in rs else -1 for r in (0, 3, 7, 11, 15)]
        print(f"{grp:3d} {min(allc):6d} {max(allc):5d}   " + " ".join(f"{e:4d}" for e in ends))
