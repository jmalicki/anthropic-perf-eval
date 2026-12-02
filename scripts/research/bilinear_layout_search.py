"""Does a record table admit the one-FMA bilinear D5 address?

The 864 computes the D5 record start as p5 = p3 + sel(b3, s1, s0) * (-(1 + b4)), so the four
D5 children of the record at p3 sit at p3 - s0, p3 - 2*s0, p3 - s1, p3 - 2*s1. This script asks
CP-SAT for 8 parent records (width W3, at free positions P_k) and their 32 children (width W5)
inside a disposable region of R words, all pairwise disjoint, for each pair of strides
(s0, s1) in a range. It reports the feasible pairs, or proves none exists. Analysis only:
1 worker, short limit per pair.

    uv run python -m scripts.research.bilinear_layout_search --w3 3 --w5 7 --region 256
"""

import argparse
import json

from ortools.sat.python import cp_model


def feasible(w3, w5, region, s0, s1, limit, parent_stride=None):
    m = cp_model.CpModel()
    ivs = []
    pos = []
    lo_off = -2 * max(s0, s1, 0)
    for k in range(8):
        if w3:
            p = m.NewIntVar(0, region - 1, f"p{k}")
            ivs.append(m.NewFixedSizeIntervalVar(p, w3, f"r{k}"))
            m.Add(p + w3 <= region)
        else:  # the parent pointer is a free value; only the children live in the region
            p = m.NewIntVar(-2 * region, 3 * region, f"p{k}")
        pos.append(p)
        for s in (s0, s1):
            for t in (1, 2):
                start = m.NewIntVar(-4 * region, 4 * region, "")
                m.Add(start == p - s * t)
                m.Add(start >= 0)
                m.Add(start + w5 <= region)
                ivs.append(m.NewFixedSizeIntervalVar(start, w5, ""))
    m.AddNoOverlap(ivs)
    for a, b in zip(pos, pos[1:]):  # symmetry: parents in increasing order
        m.Add(a < b if parent_stride is None else b == a + parent_stride)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = limit
    st = solver.Solve(m)
    name = solver.StatusName(st)
    return name, ([solver.Value(p) for p in pos] if st in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--w3", type=int, default=4, help="parent record width in the region (0: parents elsewhere)")
    ap.add_argument("--w5", type=int, default=4)
    ap.add_argument("--region", type=int, default=256)
    ap.add_argument("--smax", type=int, default=48)
    ap.add_argument("--limit", type=float, default=2.0)
    ap.add_argument(
        "--parent-stride", type=int, help="parents in heap order at this stride (e.g. 4: the native mirrored D3 table)"
    )
    a = ap.parse_args()
    out = {"w3": a.w3, "w5": a.w5, "region": a.region, "feasible": [], "unknown": [], "infeasible": 0}
    for s0 in range(-a.smax, a.smax + 1):
        for s1 in range(-a.smax, a.smax + 1):
            # Distinct starts within one parent (R29's conditions) and s0 < s1 for symmetry.
            if not (s0 and s1 and s0 < s1 and s0 != 2 * s1 and s1 != 2 * s0):
                continue
            if min(abs(d) for d in (s0, s1, s1 - s0, 2 * s1 - s0, s1 - 2 * s0, 2 * (s1 - s0))) < a.w5:
                continue  # two children of one parent would overlap
            status, pos = feasible(a.w3, a.w5, a.region, s0, s1, a.limit, a.parent_stride)
            if pos:
                out["feasible"].append({"s0": s0, "s1": s1, "parents": pos})
            elif status == "INFEASIBLE":
                out["infeasible"] += 1
            else:
                out["unknown"].append([s0, s1])
    print(
        json.dumps(
            {
                "w3": a.w3,
                "w5": a.w5,
                "region": a.region,
                "feasible_count": len(out["feasible"]),
                "infeasible": out["infeasible"],
                "unknown": len(out["unknown"]),
                "examples": out["feasible"][:3],
            }
        )
    )


if __name__ == "__main__":
    main()
