"""NW-A slot session: rebuilds, exact overlap op deltas, route rotation, 8-round layout arm.

    uv run python -m scripts.research.nwa_slot_a --out artifacts/nwa/slot-a [--parts rebuild deltas rotation layout8]

- rebuild: the plan-point kernels and scheduler JSONs of control, least-contended-8/16, budget-34
  and route6-8 (16 rounds, the graded 895 plan), kept for the docs.
- deltas: ``emission_counts`` of each one-site and multi-site overlap build minus the control's,
  divided by the number of sites: the exact per-site op delta for Stage 1.
- rotation: route6-8/-16/-32 and route15-8 (R15 groups 24-31, where the drain has STORE room) over
  the 16-point greedy neighbourhood, with the rotating-bank lowering of this branch (#277).
- layout8: the 895 plan cut to 8 rounds, control vs child-first with no sites, over the neighbourhood.

Every build is PROVED and PASSED (greedy_neighbourhood.build_one). Writes ``<out>/results.json``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from scripts.research import greedy_neighbourhood as gn

ROOT = Path(__file__).resolve().parents[2]
ENC = "aa" + "b" * 30
LC8 = [[15, 31], [15, 30], [15, 26], [15, 29], [15, 24], [15, 25], [15, 27], [15, 28]]
LC16 = LC8 + [[15, 23], [4, 30], [4, 31], [15, 16], [15, 17], [15, 20], [15, 22], [4, 20]]
BUDGET34 = [[4, g] for g in range(32)] + [[15, 31], [15, 30]]


def strided(sites):
    return {"packet_layout": "child-first", "packet_strided_selects": [[r, g, 2] for r, g in sites]}


def routes(rnd, groups):
    return {"child_arm_banks": [[rnd, g, 4] for g in groups]}


def plan_point(plan, control, over, out, tag, rounds=16):
    row = gn.build_one(plan, {**control, **over, "greedy_justify": 10}, rounds, out, tag, ENC)
    row.pop("instrs", None)
    return row


def summarize(rows):
    good = {k: r for k, r in rows.items() if r.get("proved") and r.get("passed")}
    cyc = sorted(r["cycles"] for r in good.values())
    return {
        "min": cyc[0] if cyc else None,
        "list": cyc,
        "failed": sorted(set(rows) - set(good)),
        "errors": {k: r.get("error") for k, r in rows.items() if r.get("error")},
        "lanes_plan": rows.get("plan/justify10", {}).get("lanes"),
        "peak_plan": rows.get("plan/justify10", {}).get("peak_scratch"),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=ROOT / "artifacts" / "nwa" / "slot-a")
    ap.add_argument("--parts", nargs="+", default=["rebuild", "deltas", "rotation", "layout8"])
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    plan = json.loads(gn.PLAN.read_text())
    control = dict(plan["build_options"], execution_contract="graded")
    results_path = args.out / "results.json"
    results = json.loads(results_path.read_text()) if results_path.exists() else {}

    def save():
        results_path.write_text(json.dumps(results, indent=1, default=str))

    if "rebuild" in args.parts or "deltas" in args.parts:
        arms = {
            "control": {},
            "least-contended-8": strided(LC8),
            "least-contended-16": strided(LC16),
            "budget-34": strided(BUDGET34),
            "route6-8": routes(6, range(24, 32)),
            "one-r4-g30": strided([[4, 30]]),
            "one-r15-g31": strided([[15, 31]]),
            "child-first": strided([]),
        }
        rows = {}
        for name, over in arms.items():
            rows[name] = plan_point(plan, control, over, args.out, f"plan.{name}")
            r = rows[name]
            print(
                f"rebuild {name:20} cycles {r.get('cycles')} lanes {r.get('lanes')} peak {r.get('peak_scratch')} "
                f"proved {r.get('proved')} passed {r.get('passed')} {r.get('error', '')}",
                flush=True,
            )
        results["rebuild"] = rows
        save()
        if "deltas" in args.parts:
            from scripts.emission_structure import emission_counts

            def counts(name):
                return emission_counts(json.loads((args.out / f"plan.{name}.ssa.json").read_text()))

            base = counts("control")
            deltas = {}
            for name, n in (
                ("child-first", 1),
                ("one-r4-g30", 1),
                ("one-r15-g31", 1),
                ("least-contended-8", 8),
                ("least-contended-16", 16),
                ("budget-34", 34),
            ):
                c = counts(name)
                diff = {k: c[k] - base[k] for k in base if c[k] != base[k]}
                deltas[name] = {"sites": n, "total": diff}
                print(f"delta {name:20} {diff}", flush=True)
            cf = deltas["child-first"]["total"]
            for name in deltas:
                if name != "child-first":
                    net = {k: v - cf.get(k, 0) for k, v in deltas[name]["total"].items()}
                    net.update({k: -v for k, v in cf.items() if k not in deltas[name]["total"]})
                    n = deltas[name]["sites"]
                    deltas[name]["per_site_beyond_child_first"] = {k: v / n for k, v in net.items() if v}
            results["deltas"] = deltas
            save()

    if "rotation" in args.parts:
        points = gn.neighbourhood(control)
        rot = {}
        for name, over in (
            ("control", {}),
            ("route6-8", routes(6, range(24, 32))),
            ("route6-16", routes(6, range(16, 32))),
            ("route6-32", routes(6, range(32))),
            ("route15-8", routes(15, range(24, 32))),
        ):
            (args.out / "rotation").mkdir(exist_ok=True)
            rows = gn.run_arm(name, plan, {**control, **over}, 16, args.out / "rotation", ENC, points)
            for r in rows.values():
                r.pop("instrs", None)
            rot[name] = summarize(rows)
            print(f"rotation {name}: {rot[name]}", flush=True)
            results["rotation"] = rot
            save()

    if "layout8" in args.parts:
        from scripts.research.nwa_small import reduce_plan

        small = reduce_plan(plan, 8)
        ctl8 = dict(small["build_options"], execution_contract="graded")
        points = gn.neighbourhood(ctl8)
        lay = {}
        for name, over in (("control", {}), ("child-first", strided([]))):
            (args.out / "layout8").mkdir(exist_ok=True)
            rows = gn.run_arm(name, small, {**ctl8, **over}, 8, args.out / "layout8", ENC, points)
            for r in rows.values():
                r.pop("instrs", None)
            lay[name] = summarize(rows)
            print(f"layout8 {name}: {lay[name]}", flush=True)
        results["layout8"] = lay
        save()


if __name__ == "__main__":
    main()
