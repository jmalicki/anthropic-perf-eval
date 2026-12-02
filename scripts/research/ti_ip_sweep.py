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
import math
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.research.solver_budget import run_status  # noqa: E402
from scripts.research.time_indexed_bound import heads_tails, ip_solve, lp_bound, ops_with_alternatives  # noqa: E402


def encoding_name(o, alt):
    """valu / alu-shift / flow / fma / load / add_imm / alu-derive / eliminated / store / alu."""
    keys = {k for k in alt if not k.startswith("_")}
    if o["opcode"] == "select_choice":
        return "flow" if "flow" in keys else "fma"
    if not keys:
        return "eliminated" if o["opcode"] == "vbroadcast" else "none"
    if o["opcode"] == "const_choice":
        return "load" if "load" in keys else "add_imm" if "flow" in keys else "alu-derive"
    if alt.get("alu") == 8:
        return "alu-shift"
    return next(iter(keys))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("instances", nargs="+")
    ap.add_argument("--dtime", type=float, default=60.0)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--wall", type=float, default=7200.0, help="wall-clock backstop (s)")
    ap.add_argument("--out")
    ap.add_argument(
        "--legacy-fma-field",
        action="store_true",
        help="use legacy select timing after cross-checking input JSON against its model with check_select_latency",
    )
    ap.add_argument(
        "--save-schedules",
        help="directory: write <name>.ti_schedule.json per instance (per SSA op id: encoding and lanes per cycle)",
    )
    a = ap.parse_args(argv)
    rows: list[dict[str, Any]] = []
    for spec in a.instances:
        name, rest = spec.split("=", 1)
        path, _, known = rest.partition(":")
        d = json.loads(Path(path).read_text())
        timing = {"fma_latency": True, "legacy_fma_field": a.legacy_fma_field}
        lp = lp_bound(d, verbose=False, certify=True, **timing)
        floor = lp["lp_bound"]
        cert = lp.get("certificate") or {}
        if floor is None or not (cert.get("valid") or floor == lp["critical_path"]):
            raise SystemExit(f"{name}: the LP floor lacks a valid certificate")
        ops = ops_with_alternatives(d, **timing)
        head, tail, _ = heads_tails(ops)
        horizon = d.get("total_cycles") or floor + 30
        ip = ip_solve(ops, head, tail, horizon, a.dtime, a.workers, minimize=True, lb=floor, wall=a.wall)
        sched = ip.pop("schedule", None)
        if a.save_schedules and sched:
            Path(a.save_schedules).mkdir(parents=True, exist_ok=True)
            alts = {i: al for i, _, al in ops}
            ssa = {o["id"]: o for o in d["ssa_ops"]}
            out_s = {}
            for i, items in sched.items():
                i = int(i)
                per = []
                for t, ai, lanes in items:
                    per.append({"cycle": t, "encoding": encoding_name(ssa[i], alts[i][ai]), "lanes": lanes})
                out_s[i] = per
            dest = Path(a.save_schedules) / f"{name}.ti_schedule.json"
            dest.write_text(
                json.dumps(
                    {
                        **{k: ip.get(k) for k in ("objective", "status", "dtime_used", "complete", "stopped_on")},
                        "ops": out_s,
                    },
                    indent=0,
                )
            )
            print(f"  schedule -> {dest}", flush=True)
        bound = ip.get("bound")
        row = {
            "instance": name,
            "ops": len(ops),
            "lp_floor": floor,
            "lp_certified": True,
            "ip": ip,
            "ip_floor": max(floor, math.ceil(bound)) if ip["complete"] and bound is not None else None,
            "full_model": known or None,
            "horizon": horizon,
        }
        rows.append(row)
        print(json.dumps({k: v for k, v in row.items()}), flush=True)
    print("| instance | ops | LP floor | TI IP status | TI IP opt / bound | dtime used | full model |")
    print("|---|---:|---:|---|---|---:|---|")
    for r in rows:
        ip = r["ip"]
        ob = f"{ip.get('objective', '')} / {ip.get('bound', '')}"
        print(
            f"| {r['instance']} | {r['ops']} | {r['lp_floor']} | {run_status(ip)} | {ob} | {ip['dtime_used']} | "
            f"{r['full_model'] or ''} |"
        )
    if a.out:
        Path(a.out).write_text(json.dumps({"dtime": a.dtime, "workers": a.workers, "rows": rows}, indent=1))


if __name__ == "__main__":
    main()
