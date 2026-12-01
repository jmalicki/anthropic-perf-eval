"""NW-A at reduced shapes: does the compiler's overlap / route choice pay where the loaded rung says?

Runs the greedy neighbourhood (scripts/research/greedy_neighbourhood.py, #261) of the 895 plan
at ``--rounds`` (6: the R4 consumer exists; 8: R4 and R6), control vs each variant:
``r4-N`` (child-first + demanded packet selects at R4 groups) and ``route6-N`` (bit-addressed
memory route at R6, child_arm_banks mask 4). Prints min, list and lanes per arm.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from scripts.research import greedy_neighbourhood as gn

ROOT = Path(__file__).resolve().parents[2]
R4_ORDER = [30, 31, 20, 24, 29, 21, 26, 0] + [g for g in range(32) if g not in (30, 31, 20, 24, 29, 21, 26, 0)]


def reduce_plan(plan: dict, rounds: int) -> dict:
    """The 895 plan cut to its first ``rounds`` rounds: per-round lists truncated, one shallow
    packet visit per complete tree descent, and no deep packets when the kernel is too short for
    the d5-d7 band (rounds < 8)."""
    out = json.loads(json.dumps(plan))
    out["rounds"] = rounds
    out["access"] = plan["access"][:rounds]
    visits = 1 + (rounds - 5) // 11 if rounds >= 5 else 0
    for target in (out, out["build_options"]):
        for key, value in list(target.items()):
            if isinstance(value, list) and len(value) == plan["rounds"] and key != "access":
                target[key] = value[:rounds]
        if "shallow_packet_groups" in target:
            target["shallow_packet_groups"] = target["shallow_packet_groups"][:visits]
        # 16-round-specific address carries and deep pointers do not exist at reduced shapes
        if "packet_address_flow_bias" in target:
            target["packet_address_flow_bias"] = False
        if "deep_pointer_mode" in target:
            target["deep_pointer_mode"] = "off"
            target["deep_pointer_prefix"] = None
        if rounds < 8:
            target["packet_groups"] = 0
            target["packet_grandchild_bank_limit"] = 0
            target["packet_address_reuse_prefix"] = None
            target.pop("packet_third_level_groups", None)
    out["build_options"]["rounds"] = rounds
    return out


def arms(rounds):
    out = {}
    for n in (8, 16, 32):
        out[f"r4-{n}"] = {"packet_layout": "child-first", "packet_strided_selects": [[4, g, 2] for g in R4_ORDER[:n]]}
    if rounds >= 7:
        for n in (8, 16, 32):
            out[f"route6-{n}"] = {"child_arm_banks": [[6, g, 4] for g in range(32 - n, 32)]}
    return out


def summary(rows):
    good = [r for r in rows.values() if r.get("proved") and r.get("passed")]
    cyc = sorted(r["cycles"] for r in good)
    return {
        "min": cyc[0] if cyc else None,
        "list": cyc,
        "failed": sorted(k for k, r in rows.items() if r not in good),
        "lanes_plan": rows.get("plan/justify10", {}).get("lanes"),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rounds", type=int, nargs="+", default=[6, 8])
    ap.add_argument("--out", type=Path, default=ROOT / "artifacts" / "nwa" / "small")
    args = ap.parse_args()
    full = json.loads(gn.PLAN.read_text())
    results = {}
    for rounds in args.rounds:
        plan = reduce_plan(full, rounds)
        control = dict(plan["build_options"], execution_contract="graded")
        points = gn.neighbourhood(control)
        out = args.out / f"r{rounds}"
        out.mkdir(parents=True, exist_ok=True)
        ctl = gn.run_arm("control", plan, control, rounds, out, "aa" + "b" * 30, points)
        results[rounds] = {"control": summary(ctl)}
        print(f"== rounds {rounds} control: {results[rounds]['control']}", flush=True)
        for name, over in arms(rounds).items():
            rows = gn.run_arm(name, plan, {**control, **over}, rounds, out, "aa" + "b" * 30, points)
            s = summary(rows)
            c = results[rounds]["control"]["min"]
            s["verdict"] = (
                "PAYS"
                if s["min"] is not None and c is not None and s["min"] < c
                else "equal min"
                if s["min"] == c
                else "LOSES"
            )
            results[rounds][name] = s
            print(f"== rounds {rounds} {name}: {s}", flush=True)
        for rows in (ctl,):
            for r in rows.values():
                r.pop("instrs", None)
    (args.out / "results.json").write_text(json.dumps(results, indent=1, default=str))


if __name__ == "__main__":
    main()
