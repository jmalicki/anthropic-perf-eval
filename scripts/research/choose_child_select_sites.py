"""Stage 1 site choice for the child-select consumer (NW-A), priced by the joint budget.

Every (round, group) site at rounds 4, 6 and 15 takes one of three forms. Costs per site are
relative to pack-XOR (measured from the tapes, docs/research/child-select-consumer.md):

    dual     (pack-XOR, today)        lanes   0  FLOW  0  LOAD 0  STORE  0
    overlap  (demanded packet select) lanes  -8  FLOW +1  LOAD 0  STORE  0
    route    (bit-addressed stores)   lanes  -8  FLOW  0  LOAD +1 STORE +16

Given the native kernel's issue counts and a target cycle count T, the sites are filled in the
order R4, R6, R15 (R15 sits in the drain), each group in index order, first with ``overlap`` while
FLOW stays within T minus a reserve, then with ``route`` while LOAD and STORE stay within 2T minus
their reserves. The output is the build-option fragment for the overlap sites, which the native
compiler already emits (``packet_layout: child-first`` and ``packet_strided_selects`` rows
``[round, group, 2]``; only two-level packets, i.e. R4 and R15 on the 895 plan), plus the route sites
as ``child_arm_banks`` rows ``[round, group, 4]`` (the pack_xor route lowering, not yet compiled).

This is a budget, not a schedule: a site that fits the counts can still lengthen a dependency
chain (one more operation after the hash output at that round) or exceed scratch.
"""
from __future__ import annotations

import argparse
import json

COSTS = {"overlap": {"lanes": -8, "flow": 1, "load": 0, "store": 0},
         "route": {"lanes": -8, "flow": 0, "load": 1, "store": 16}}
OVERLAP_ROUNDS = (4, 15)  # demanded packet selects need a two-level packet; R6's has three levels
GRADED_895 = {"lanes": 53270, "flow": 846, "load": 1684, "store": 1087}


def choose(target, base=GRADED_895, rounds=(4, 6, 15), groups=32, reserve=None, allow_route=True,
           flow_funding=0):
    """Return per-site forms and the resulting issue counts. ``flow_funding`` is FLOW removed
    elsewhere (e.g. one address vselect per group at R3 and R14 with the bilinear form: 64)."""
    reserve = reserve or {"flow": 0, "load": 0, "store": 0}
    used = dict(base)
    used["flow"] -= flow_funding
    caps = {"flow": target - reserve["flow"], "load": 2 * target - reserve["load"],
            "store": 2 * target - reserve["store"]}
    forms = {}
    for rnd in rounds:
        for g in range(groups):
            menu = [f for f in ("overlap", "route") if (f != "route" or allow_route)
                    and (f != "overlap" or rnd in OVERLAP_ROUNDS)]
            for form in menu:
                cost = COSTS[form]
                if all(used[e] + cost[e] <= caps[e] for e in caps):
                    for e, d in cost.items():
                        used[e] += d
                    forms[(rnd, g)] = form
                    break
            else:
                forms[(rnd, g)] = "dual"
    lane_floor = -(-used["lanes"] // 60)
    return forms, used, lane_floor


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--target", type=int, default=880)
    parser.add_argument("--flow-funding", type=int, default=0,
                        help="FLOW removed elsewhere (64 = bilinear R3 and R14 addresses)")
    parser.add_argument("--no-route", action="store_true", help="overlap sites only (what compiles today)")
    args = parser.parse_args()
    forms, used, floor = choose(args.target, allow_route=not args.no_route, flow_funding=args.flow_funding)
    overlap = sorted([r, g, 2] for (r, g), f in forms.items() if f == "overlap")
    route = sorted([r, g] for (r, g), f in forms.items() if f == "route")
    summary = {f: sum(1 for v in forms.values() if v == f) for f in ("overlap", "route", "dual")}
    print(json.dumps({
        "target": args.target, "flow_funding": args.flow_funding, "sites": summary,
        "issues_after": used, "lane_floor_after": floor,
        "build_options": {"packet_layout": "child-first", "packet_strided_selects": overlap} if overlap else {},
        "route_build_options": {"child_arm_banks": [[r, g, 4] for r, g in route]} if route else {},
    }, indent=1))


if __name__ == "__main__":
    main()
