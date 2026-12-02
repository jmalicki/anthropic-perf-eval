"""NW-A dose-response session: CONTROL vs child-select variants over one greedy neighbourhood.

Uses scripts/research/greedy_neighbourhood.py (PR #261): every arm is built at the same 16
greedy settings (the plan's, stagger +-1, groups in flight one step down, inflation 0.98, each
non-default priority back to ``key``; each with and without justification), PROVED and PASSED.
A variant pays only if its min beats the control's min; equal mins with fewer lanes are banked.

Variants (all on the graded 895 plan, address forms rematerialised per build):
- ``child-first``: packet_layout child-first, no sites (the layout cost alone);
- ``r4-N``: child-first + demanded packet selects at the N least FLOW-contended R4 groups;
- ``least-contended-N``: the N least contended R4/R15 sites (on the 895, R15 groups 23-31);
- ``budget-34``: R4 all 32 then the 2 least contended R15 sites (the joint budget at 880);
- ``route6-N``: packed layout + the bit-addressed memory route at R6 for the last N groups
  (child_arm_banks mask 4).

For each arm's minimum kernel it also runs the strict upstream suite and the frame-preserving
contract check (scripts/memory_contract_report.py, PR #262). Writes ``--json``.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from scripts.research import greedy_neighbourhood as gn
from scripts.research.build_child_select_sites import flow_contention

ROOT = Path(__file__).resolve().parents[2]


def variants(control_kernel: Path, doses=(8, 16), route_doses=(8, 16, 32)):
    contention = flow_contention(control_kernel, None)
    order = sorted(contention, key=lambda s: (contention[s], s))
    r4 = [s for s in order if s[0] == 4]
    budget = r4 + [s for s in order if s[0] == 15]
    strided = lambda sites: {"packet_layout": "child-first", "packet_strided_selects": [[r, g, 2] for r, g in sites]}
    out = {"child-first": strided([])}
    for n in doses:
        out[f"r4-{n}"] = strided(r4[:n])
    for n in doses:
        out[f"least-contended-{n}"] = strided(order[:n])
    out["budget-34"] = strided(budget[:34])
    for n in route_doses:
        out[f"route6-{n}"] = {"child_arm_banks": [[6, g, 4] for g in range(32 - n, 32)]}
    return out


def check_kernel(path: Path) -> dict:
    strict = subprocess.run(
        ["sh", "scripts/check_upstream.sh", "--strict", "--kernel", str(path)], cwd=ROOT, capture_output=True, text=True
    )
    contract = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.memory_contract_report",
            "--kernel",
            str(path),
            "--contract",
            "frame-preserving",
            "--enforce",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    return {"strict": strict.returncode == 0, "frame_preserving": contract.returncode == 0}


def summarize(name, rows):
    good = {k: r for k, r in rows.items() if r.get("proved") and r.get("passed")}
    cyc = sorted(r["cycles"] for r in good.values())
    best = min(good, key=lambda k: (good[k]["cycles"], good[k]["lanes"])) if good else None
    return {
        "min": cyc[0] if cyc else None,
        "list": cyc,
        "failed": sorted(set(rows) - set(good)),
        "best_setting": best,
        "best_lanes": good[best]["lanes"] if best else None,
        "lanes_at_plan": rows.get("plan/justify10", {}).get("lanes"),
        "sites": {k: v for k, v in (rows.get("plan/justify10", {}).get("transform_sites") or {}).items()},
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=ROOT / "artifacts" / "nwa" / "session")
    ap.add_argument("--json", type=Path, default=ROOT / "artifacts" / "nwa" / "session.json")
    ap.add_argument("--only-variants", nargs="*")
    ap.add_argument("--rounds", type=int, default=16)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    plan = json.loads(gn.PLAN.read_text())
    control = dict(plan["build_options"], execution_contract="graded")
    points = gn.neighbourhood(control)
    encoding = "aa" + "b" * 30
    results = {"rounds": args.rounds, "points": [p for p, _ in points], "arms": {}}
    rows = gn.run_arm("control", plan, control, args.rounds, args.out, encoding, points)
    results["arms"]["control"] = {"summary": summarize("control", rows)}
    ctl_rows = rows
    control_kernel = args.out / "control.plan.justify10.kernel.json"
    for name, over in variants(control_kernel).items():
        if args.only_variants and name not in args.only_variants:
            continue
        vrows = gn.run_arm(name, plan, {**control, **over}, args.rounds, args.out, encoding, points)
        for label, r in vrows.items():
            if "instrs" in r and "instrs" in ctl_rows.get(label, {}):
                r["first_divergence"] = gn.first_divergence(ctl_rows[label]["instrs"], r["instrs"])
        summary = summarize(name, vrows)
        if summary["best_setting"]:
            kernel = args.out / f"{name}.{summary['best_setting'].replace('/', '.')}.kernel.json"
            summary.update(check_kernel(kernel))
        summary["first_divergence"] = {k: r.get("first_divergence") for k, r in vrows.items()}
        summary["cycles"] = {k: r.get("cycles") for k, r in vrows.items()}
        summary["errors"] = {k: r["error"] for k, r in vrows.items() if r.get("error")}
        summary["overrides"] = over
        results["arms"][name] = {"summary": summary}
        c = results["arms"]["control"]["summary"]["min"]
        verdict = (
            "PAYS"
            if summary["min"] is not None and summary["min"] < c
            else "equal min"
            if summary["min"] == c
            else "LOSES"
        )
        summary["verdict"] = verdict
        print(
            f"== {name}: min {summary['min']} list {summary['list']} failed {summary['failed']} "
            f"lanes(plan) {summary['lanes_at_plan']} strict {summary.get('strict')} "
            f"frame {summary.get('frame_preserving')} -> {verdict}",
            flush=True,
        )
        args.json.write_text(json.dumps(results, indent=1, default=str))
    results["arms"]["control"]["summary"]["cycles"] = {k: r.get("cycles") for k, r in ctl_rows.items()}
    args.json.write_text(json.dumps(results, indent=1, default=str))


if __name__ == "__main__":
    main()
