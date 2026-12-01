"""NW-A as Stage 1 choice data: per-site alternatives, calibrated costs, windowed constraints.

User ruling (WORKER_RULES.md, "Options are for ablation"): the site choice belongs to CP-SAT. This
script does not pick sites. It exports what a Stage 1 model needs to pick them, from a control
calendar (kernel JSON; the 895's plan-point kernel for the 16-round data), and checks that the
constraints separate the measured ablation arms.

Per site (round r, group g) the alternatives are:

    dual     (pack-XOR, today)             lanes  0  FLOW  0  LOAD 0  STORE  0  latency  0
    overlap  (demanded packet select)      lanes -8  FLOW +1  LOAD 0  STORE  0  latency +1
    route    (bit-addressed memory route)  lanes -8  FLOW  0  LOAD +1 STORE +16 latency +1..2

with eligibility: overlap only at two-level child-first packets (rounds 4 and 15 on the 895
plan), route at any pack-XOR site (rounds 4, 6, 15). Choosing overlap anywhere also requires the
child-first layout (one plan-wide literal, measured +1 cycle on its own at 16 rounds).

Greedy-achievable estimates over the control calendar's bundles. These are NOT Stage 1 model rows:
the model may contain only rows valid for every schedule of the chosen op graph, and these predict
what the greedy achieves on one calendar, so they may rank or warn, never exclude
(docs/research/child-select-site-model.md):

    (W)  for every window [a, a + W):  sum of overlap sites whose child select issues in it
                                       <= FLOW slots the control leaves idle in it
    (S)  for every window [a, a + W):  16 * (route sites in it) <= STORE slots idle in it
    (B)  route sites use at most ROUTE_BANKS (bank, sink) lease pairs; each pair costs 16 words of
         the Indices+Values span and 16 scratch words for its address vectors while in use

W = 32 fits the measured arms (docs/research/child-select-consumer.md, "Stage 1 design
note"): it admits least-contended-8 (paid 894) and rejects r4-8, r4-16 and budget-34 (895, 895,
903). One known miss: least-contended-16 is +1 over (W) and still paid 894.

``export`` writes the per-site rows (select cycle, eligible forms, costs) and the idle FLOW/STORE
prefix sums. ``check`` evaluates named site sets against (W)/(S). ``reference`` solves a small
CP-SAT model (one worker, <= 10 s) that maximises lanes saved under the estimates (W) and (S); (B)
is not enforced there. It is a reference for the Stage 1 integration (W2), not the choice.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

COSTS = {
    "dual": {"lanes": 0, "flow": 0, "load": 0, "store": 0, "latency": 0},
    "overlap": {"lanes": -8, "flow": 1, "load": 0, "store": 0, "latency": 1},
    # latency: the lower end of the measured +1 to +2 operations after the hash output
    "route": {"lanes": -8, "flow": 0, "load": 1, "store": 16, "latency": 1},
}
OVERLAP_ROUNDS = (4, 15)
ROUTE_ROUNDS = (4, 6, 15)
ROUTE_BANKS = 4

MEASURED = {  # ablation arms at 16 rounds on the 895 plan (neighbourhood min; control 895)
    "least-contended-8": ([[15, 31], [15, 30], [15, 26], [15, 29], [15, 24], [15, 25], [15, 27], [15, 28]], 894),
    "least-contended-16": (
        [
            [15, 31],
            [15, 30],
            [15, 26],
            [15, 29],
            [15, 24],
            [15, 25],
            [15, 27],
            [15, 28],
            [15, 23],
            [4, 30],
            [4, 31],
            [15, 16],
            [15, 17],
            [15, 20],
            [15, 22],
            [4, 20],
        ],
        894,
    ),
    "r4-8": ([[4, 30], [4, 31], [4, 20], [4, 24], [4, 29], [4, 21], [4, 26], [4, 0]], 895),
    "r4-16": ([[4, g] for g in (30, 31, 20, 24, 29, 21, 26, 0, 1, 2, 3, 4, 5, 6, 7, 8)], 895),
    "budget-34": ([[4, g] for g in range(32)] + [[15, 31], [15, 30]], 903),
}


def export(kernel_path: Path) -> dict:
    from scripts.research.child_select_consumer import Trace

    trace = Trace(kernel_path)
    flow_idle = [0 if b.get("flow") else 1 for b in trace.program]
    store_idle = [2 - len(b.get("store", ())) for b in trace.program]
    sites = []
    for rnd in sorted(set(OVERLAP_ROUNDS) | set(ROUTE_ROUNDS)):
        for g in range(32):
            slots = trace.slice_instances(rnd, g)
            selects = [c for e, c, _ in slots if e == "flow"]
            if not selects:
                continue
            forms = (
                ["dual"] + (["overlap"] if rnd in OVERLAP_ROUNDS else []) + (["route"] if rnd in ROUTE_ROUNDS else [])
            )
            sites.append({"round": rnd, "group": g, "select_cycle": max(selects), "forms": forms})
    return {
        "kernel": str(kernel_path),
        "bundles": len(trace.program),
        "costs": COSTS,
        "flow_idle": flow_idle,
        "store_idle": store_idle,
        "sites": sites,
        "route_banks": ROUTE_BANKS,
    }


def overload(data: dict, chosen: dict, window: int) -> dict:
    """Worst (demand - idle) over all windows for FLOW (overlap sites) and STORE (route sites)."""
    cycle = {(s["round"], s["group"]): s["select_cycle"] for s in data["sites"]}
    out = {}
    for engine, form, per in (("flow", "overlap", 1), ("store", "route", 16)):
        idle = data[f"{engine}_idle"]
        prefix = [0]
        for x in idle:
            prefix.append(prefix[-1] + x)
        cs = sorted(cycle[s] for s, f in chosen.items() if f == form)
        worst = None
        for a in range(len(idle)):
            dem = per * sum(1 for c in cs if a <= c < a + window)
            if dem:
                over = dem - (prefix[min(len(idle), a + window)] - prefix[a])
                worst = over if worst is None else max(worst, over)
        out[engine] = worst
    return out


def check(data: dict, window: int) -> list:
    rows = []
    for name, (sites, measured) in MEASURED.items():
        o = overload(data, {tuple(s): "overlap" for s in sites}, window)
        rows.append(
            {
                "arm": name,
                "measured_min": measured,
                "flow_overload": o["flow"],
                "admitted": (o["flow"] or 0) <= 0,
                "paid": measured < 895,
            }
        )
    return rows


def reference(data: dict, window: int, seconds: float = 10.0, forms=("overlap", "route")) -> dict:
    """Max lanes saved subject to the estimates (W) and (S); (B) is not enforced. One worker; a
    reference for Stage 1, not a choice."""
    from ortools.sat.python import cp_model  # lazily: never alongside scheduler_rs

    m = cp_model.CpModel()
    x = {}
    for s in data["sites"]:
        for f in s["forms"]:
            if f != "dual" and f in forms:
                x[(s["round"], s["group"], f)] = m.NewBoolVar(f"{s['round']}_{s['group']}_{f}")
        choices = [x[k] for k in x if k[:2] == (s["round"], s["group"])]
        if choices:
            m.Add(sum(choices) <= 1)
    for engine, form, per in (("flow", "overlap", 1), ("store", "route", 16)):
        idle = data[f"{engine}_idle"]
        for a in range(0, len(idle)):
            members = [
                v
                for (r, g, f), v in x.items()
                if f == form
                and a
                <= next(s["select_cycle"] for s in data["sites"] if (s["round"], s["group"]) == (r, g))
                < a + window
            ]
            if members:
                m.Add(per * sum(members) <= sum(idle[a : a + window]))
    m.Maximize(sum(8 * v for v in x.values()))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = seconds
    status = solver.Solve(m)
    chosen = sorted([r, g, f] for (r, g, f), v in x.items() if solver.Value(v))
    return {
        "status": solver.StatusName(status),
        "lanes_saved": int(solver.ObjectiveValue()),
        "chosen": chosen,
        "note": "route sites are bank-limited (B) only in the integration model; here (S) alone binds them",
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["export", "check", "reference"])
    ap.add_argument("--kernel", type=Path, required=True, help="control kernel JSON (calendar the windows come from)")
    ap.add_argument("--window", type=int, default=32)
    ap.add_argument(
        "--forms",
        nargs="+",
        default=["overlap", "route"],
        help="alternatives offered to the reference model (route is uncalibrated: its measured "
        "arms lost to bank serialisation, which only (B) with rotation addresses)",
    )
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    data = export(args.kernel)
    if args.mode == "export":
        text = json.dumps(data | {"window": args.window})
        (args.out.write_text(text) if args.out else print(text))
    elif args.mode == "check":
        print(json.dumps(check(data, args.window), indent=1))
    else:
        print(json.dumps(reference(data, args.window, forms=tuple(args.forms)), indent=1))


if __name__ == "__main__":
    main()
