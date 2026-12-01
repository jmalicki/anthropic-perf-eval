"""Ablation: the greedy's select overflow on W2's all64 Stage 1 graph (measurement, not a tuned option).

    uv run python -m scripts.research.nwa_select_overflow OPTIONS.json --out DIR

The all64 graph (overlap at all 64 R4/R15 sites + child-first + cached-pair + hash-tail-fold +
header-read) has valid bound 883 but schedules at 953 with the greedy, which issues every
SelectChoice on the single FLOW slot. ``--greedy-select-overflow valu`` lets a SelectChoice take its
multiply-add form when FLOW is taken (``--greedy-select-overflow-limit N`` caps how many). In CP-SAT
the encoding of each SelectChoice is already a literal the solver owns; this only measures what the
greedy reaches with the switch, as a data point and a warm start.

Arms: as-is, overflow unlimited, and limits 24/32/48, each over the 8 justified settings of
greedy_neighbourhood. Every build PROVED and PASSED; the strided-site count is checked against
the options (``demanded_packet_select`` ops = 2 per site).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from scripts.research import greedy_neighbourhood as gn

ROOT = Path(__file__).resolve().parents[2]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("options", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--limits", nargs="*", type=int, default=[24, 32, 48])
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    plan = json.loads(gn.PLAN.read_text())
    options = json.loads(args.options.read_text())
    options.pop("address_forms", None)  # rematerialised per build (aa + 30 x b)
    plan["build_options"] = options
    sites = len(options.get("packet_strided_selects") or [])
    points = gn.neighbourhood(options, justified_only=True)
    arms = {"as-is": {}, "overflow": {"greedy_select_overflow": "valu"}}
    for n in args.limits:
        arms[f"overflow-{n}"] = {"greedy_select_overflow": "valu", "greedy_select_overflow_limit": n}
    results = {}
    for name, over in arms.items():
        rows = gn.run_arm(name, plan, {**options, **over}, 16, args.out, "aa" + "b" * 30, points)
        good = {k: r for k, r in rows.items() if r.get("proved") and r.get("passed")}
        summary = {
            "min": min((r["cycles"] for r in good.values()), default=None),
            "list": sorted(r["cycles"] for r in good.values()),
            "failed": sorted(set(rows) - set(good)),
            "errors": {k: r.get("error") for k, r in rows.items() if r.get("error")},
        }
        # validity: the strided sites all became demanded packet selects
        best = min(good, key=lambda k: good[k]["cycles"]) if good else None
        if best:
            tag = f"{name}.{best.replace('/', '.')}"
            ssa_path = args.out / f"{tag}.ssa.json"
            if ssa_path.exists():
                ops = json.loads(ssa_path.read_text())["ssa_ops"]
                summary["demanded_selects"] = sum(op["opcode"] == "demanded_packet_select" for op in ops)
                summary["sites_ok"] = summary["demanded_selects"] == 2 * sites
            kernel = args.out / f"{tag}.kernel.json"
            summary["best_setting"] = best
            summary["lanes"] = good[best]["lanes"]
            summary["peak"] = good[best]["peak_scratch"]
            if good[best]["cycles"] < 891:
                strict = subprocess.run(
                    ["sh", "scripts/check_upstream.sh", "--strict", "--kernel", str(kernel)],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                )
                summary["strict"] = strict.returncode == 0
        results[name] = summary
        print(f"== {name}: {summary}", flush=True)
        for r in rows.values():
            r.pop("instrs", None)
        (args.out / "results.json").write_text(json.dumps(results, indent=1, default=str))


if __name__ == "__main__":
    main()
