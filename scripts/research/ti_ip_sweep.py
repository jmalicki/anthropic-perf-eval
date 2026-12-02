#!/usr/bin/env python3
"""Time-indexed relaxation IP solved to optimality as a makespan floor, over a set of instances.

For each instance (a scheduler JSON): the certified LP floor (FMA latency, exact certificate) and
the relaxation's integer program minimised by CP-SAT (``time_indexed_bound.ip_solve``) within a
deterministic budget. OPTIMAL there = the relaxation's optimum, a floor for the model as valid as
the relaxation (argued, see time_indexed_bound.py); otherwise the IP's bound, never below the LP
floor. What the relaxation omits (so its optimum is a bound, not a schedule): scratch, lane-wise
precedence (lanes are counts), the CSE-shared subtract and the ALU-derived constants' extra
operands; latencies are minimal except the multiply-add select's 2. Choices are modelled as
alternatives (shift as 8 ALU lanes, select FLOW / multiply-add, every constant encoding,
vbroadcast elimination as no slot). A solver-slot (S) job.

Run: uv run python -m scripts.research.ti_ip_sweep NAME=SCHED.json[:KNOWN] ... --dtime 60 --workers 4 --out OUT.json
     (KNOWN: the full model's proved optimum, or LB-UB)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.research.time_indexed_bound import heads_tails, ip_solve, lp_bound, ops_with_alternatives  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("instances", nargs="+")
    ap.add_argument("--dtime", type=float, default=60.0)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    rows = []
    for spec in a.instances:
        name, rest = spec.split("=", 1)
        path, _, known = rest.partition(":")
        d = json.loads(Path(path).read_text())
        lp = lp_bound(d, verbose=False, certify=True, fma_latency=True)
        ops = ops_with_alternatives(d, fma_latency=True)
        head, tail, _ = heads_tails(ops)
        horizon = d.get("total_cycles") or lp["lp_bound"] + 30
        ip = ip_solve(ops, head, tail, horizon, a.dtime, a.workers, minimize=True, lb=lp["lp_bound"])
        ip.pop("schedule", None)
        cert = lp.get("certificate") or {}
        row = {
            "instance": name,
            "ops": len(ops),
            "lp_floor": lp["lp_bound"],
            "lp_certified": bool(cert.get("valid")) or lp["lp_bound"] == lp["critical_path"],
            "ip": ip,
            "ip_floor": int(ip["objective"]) if ip["status"] == "OPTIMAL" else int(-(-ip.get("bound", 0) // 1)),
            "full_model": known or None,
            "horizon": horizon,
        }
        rows.append(row)
        print(json.dumps({k: v for k, v in row.items()}), flush=True)
    print("| instance | ops | LP floor | TI IP status | TI IP opt / bound | dtime used | wall | full model |")
    print("|---|---:|---:|---|---|---:|---:|---|")
    for r in rows:
        ip = r["ip"]
        ob = f"{ip.get('objective', '')} / {ip.get('bound', '')}"
        print(
            f"| {r['instance']} | {r['ops']} | {r['lp_floor']} | {ip['status']} | {ob} | {ip['dtime_used']} | "
            f"{ip['wall']} | {r['full_model'] or ''} |"
        )
    if a.out:
        Path(a.out).write_text(json.dumps({"dtime": a.dtime, "workers": a.workers, "rows": rows}, indent=1))


if __name__ == "__main__":
    main()
