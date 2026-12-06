"""Independent cross-engine pressure control for conditional clock bounds."""

import json

from solver.control_dispatch.boundary import BoundaryArm, solve_region
from solver.control_dispatch.clock_windows import clock_window_bound
from solver.control_dispatch.schedule import IssueGraph


def fixture():
    names = ("tag", "mobile", "follower", "late")
    fixed = ((0, 1), (1, 1), (3, 2))
    edges = ((1, 2, 1),)
    original = IssueGraph(((("load", 1),), (("load", 1),), (("flow", 1),), (("flow", 1),)), edges, fixed)
    alternate = IssueGraph(((("load", 1),), (("alu", 1),), (("flow", 1),), (("flow", 1),)), edges, fixed)
    return (
        BoundaryArm("original", names, original, (0, 0, 0, 2), (1, 1, 2, 2), (1, 0, 1, 2)),
        BoundaryArm("alternate", names, alternate, (0, 0, 0, 2), (1, 1, 2, 2), (0, 0, 1, 2)),
    ), {"load": 1, "alu": 1, "flow": 1}


def run():
    arms, capacities = fixture()
    # Exhaust the independently enumerated physical domains at both horizons.
    from itertools import product

    reference = {}
    for horizon in (4, 5):
        for chosen, mobile_engine in (("original", "load"), ("alternate", "alu")):
            feasible = []
            for tag, mobile, follower, late in product(range(horizon), repeat=4):
                if tag > 1 or mobile > 1 or late != 2 or follower + 2 > horizon or late + 2 > horizon:
                    continue
                if follower <= mobile or follower == late or (mobile_engine == "load" and tag == mobile):
                    continue
                feasible.append((tag, mobile, follower, late))
            reference[chosen, horizon] = min(feasible)[0]
    if reference != {("original", 4): 1, ("alternate", 4): 0, ("original", 5): 0, ("alternate", 5): 0}:
        raise ValueError("unexpected pressure reference")
    unpropagated = clock_window_bound(arms[0], capacities, issue="tag", horizon=4, passes=0)
    if unpropagated["lower"] != 0:
        raise ValueError("control must need joint propagation")
    results = {}
    for mode, cutoff in (("baseline", None), ("strengthened", 4)):
        rows = {}
        for fixed in ("original", "alternate", None):
            row, dates = solve_region(
                arms, capacities, horizon=4, budget=1, fixed=fixed, tie_issue="tag", clock_cutoff=cutoff, metrics=True
            )
            if row["status"] != "OPTIMAL" or row["tie_tick"] != reference[row["selected"], 4]:
                raise ValueError("solver optimum differs from exhaustive pressure reference")
            rows[fixed or "open"] = row | {"dates": dates}
        results[mode] = rows
    scoped, dates = solve_region(
        arms,
        capacities,
        horizon=5,
        budget=1,
        fixed="original",
        pinned={"tag": 0},
        tie_issue="tag",
        clock_cutoff=4,
        metrics=True,
    )
    if scoped["status"] != "OPTIMAL" or scoped["cycles"] != 5 or scoped["tie_tick"] != 0:
        raise ValueError("cut for short horizon leaked into longer schedule")
    return results | {
        "exhaustive_earliest": {f"{arm}:{finish}": date for (arm, finish), date in reference.items()},
        "unpropagated": unpropagated,
        "longer_horizon_scope_check": scoped | {"dates": dates},
    }


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True, indent=2))
