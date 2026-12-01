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

COSTS = {
    "overlap": {"lanes": -8, "flow": 1, "load": 0, "store": 0},
    "route": {"lanes": -8, "flow": 0, "load": 1, "store": 16},
}
OVERLAP_ROUNDS = (4, 15)  # demanded packet selects need a two-level packet; R6's has three levels
GRADED_895 = {"lanes": 53270, "flow": 846, "load": 1684, "store": 1087}


def choose(target, base=GRADED_895, rounds=(4, 6, 15), groups=32, reserve=None, allow_route=True, flow_funding=0):
    """Return per-site forms and the resulting issue counts. ``flow_funding`` is FLOW removed
    elsewhere (e.g. one address vselect per group at R3 and R14 with the bilinear form: 64)."""
    reserve = reserve or {"flow": 0, "load": 0, "store": 0}
    used = dict(base)
    used["flow"] -= flow_funding
    caps = {
        "flow": target - reserve["flow"],
        "load": 2 * target - reserve["load"],
        "store": 2 * target - reserve["store"],
    }
    forms = {}
    for rnd in rounds:
        for g in range(groups):
            menu = [
                f
                for f in ("overlap", "route")
                if (f != "route" or allow_route) and (f != "overlap" or rnd in OVERLAP_ROUNDS)
            ]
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


def choose_windowed(kernel_path, window=32, rounds=OVERLAP_ROUNDS, limit=None):
    """Overlap sites priced per time window of the control's calendar, not per kernel.

    For every site the cycle of its child select in ``kernel_path`` is taken; sites are added in
    order of least local FLOW contention while, in every window of ``window`` bundles, the
    number of added sites stays within the FLOW slots the control leaves idle there. On the
    graded 895 with W = 32 this admits the R15 drain sites (least-contended-8 fits with 2 to
    spare, and paid 894) and rejects budget-34 (+5 over in its worst window; it lost, 903).
    """
    from pathlib import Path
    from scripts.research.child_select_consumer import Trace

    trace = Trace(Path(kernel_path))
    idle = [0 if bundle.get("flow") else 1 for bundle in trace.program]
    prefix = [0]
    for x in idle:
        prefix.append(prefix[-1] + x)
    cycle = {}
    for rnd in rounds:
        for g in range(32):
            selects = [c for e, c, _ in trace.slice_instances(rnd, g) if e == "flow"]
            if selects:
                cycle[(rnd, g)] = max(selects)

    def busy_near(c):
        return sum(1 - idle[i] for i in range(max(0, c - 8), min(len(idle), c + 9)))

    chosen = []
    for site in sorted(cycle, key=lambda s: (busy_near(cycle[s]), s)):
        if limit is not None and len(chosen) >= limit:
            break
        trial = sorted(cycle[x] for x in chosen + [site])
        ok = all(
            sum(1 for c in trial if a <= c < a + window) <= prefix[min(len(idle), a + window)] - prefix[a]
            for a in range(max(0, cycle[site] - window + 1), cycle[site] + 1)
        )
        if ok:
            chosen.append(site)
    return chosen


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--target", type=int, default=880)
    parser.add_argument(
        "--flow-funding", type=int, default=0, help="FLOW removed elsewhere (64 = bilinear R3 and R14 addresses)"
    )
    parser.add_argument("--no-route", action="store_true", help="overlap sites only (what compiles today)")
    parser.add_argument("--kernel", help="control kernel JSON: price FLOW per time window of its calendar")
    parser.add_argument("--window", type=int, default=32)
    args = parser.parse_args()
    if args.kernel:
        chosen = choose_windowed(args.kernel, args.window)
        print(
            json.dumps(
                {
                    "window": args.window,
                    "sites": len(chosen),
                    "build_options": {
                        "packet_layout": "child-first",
                        "packet_strided_selects": [[r, g, 2] for r, g in chosen],
                    },
                },
                indent=1,
            )
        )
        return
    forms, used, floor = choose(args.target, allow_route=not args.no_route, flow_funding=args.flow_funding)
    overlap = sorted([r, g, 2] for (r, g), f in forms.items() if f == "overlap")
    route = sorted([r, g] for (r, g), f in forms.items() if f == "route")
    summary = {f: sum(1 for v in forms.values() if v == f) for f in ("overlap", "route", "dual")}
    print(
        json.dumps(
            {
                "target": args.target,
                "flow_funding": args.flow_funding,
                "sites": summary,
                "issues_after": used,
                "lane_floor_after": floor,
                "build_options": {"packet_layout": "child-first", "packet_strided_selects": overlap} if overlap else {},
                "route_build_options": {"child_arm_banks": [[r, g, 4] for r, g in route]} if route else {},
            },
            indent=1,
        )
    )


if __name__ == "__main__":
    main()
