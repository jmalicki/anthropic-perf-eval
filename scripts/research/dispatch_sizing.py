"""Where could indirect dispatch pay in our kernel? Per-round and windowed LOAD / FLOW census.

Dispatch (docs/research/dispatch-rungs.md, native-chain) trades, per group of 8 lanes at a
depth-3 site: 8 gather LOADs for a share of a table load (-7.25 LOAD), and the site's
address or node selects for 4.25 jumps (+4.25 FLOW minus the FLOW it removes), plus 8
STOREs. This script measures, on a real kernel and its scheduler JSON:

  - executed issues per engine, and the LOAD and FLOW floors (LOAD / 2, FLOW / 1);
  - per round: tree depth, LOAD ops, FLOW ops by opcode, and the cycle span of the round;
  - per window of W bundles (default 32): FLOW and LOAD slack, so FLOW is priced where it is
    spent, not over the whole kernel.

and then an upper estimate of what dispatching depth-d gather sites would save, under the
windowed FLOW constraint. It counts; it builds nothing.

    uv run python -m scripts.research.dispatch_sizing KERNEL.json SCHED.json [--window 32]
"""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

ENGINES = ("alu", "valu", "load", "store", "flow")
CAPS = {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1}


@dataclass
class RoundIssues:
    depths: Counter[int] = field(default_factory=Counter)
    load: Counter[str] = field(default_factory=Counter)
    flow: Counter[str] = field(default_factory=Counter)
    cycles: list[int] = field(default_factory=list)


def per_cycle(instrs):
    return [{e: len(b.get(e, ())) for e in ENGINES} for b in instrs]


def census(instrs, sched, window: int):
    cycles = per_cycle(instrs)
    n = len(cycles)
    totals = {e: sum(c[e] for c in cycles) for e in ENGINES}
    ops = [o for o in sched["ssa_ops"] if o.get("cycle") is not None and o["cycle"] >= 0]
    by_round = defaultdict(RoundIssues)
    for o in ops:
        info = o.get("source_info") or {}
        r = info.get("round")
        if r is None:
            continue
        row = by_round[r]
        if info.get("tree_depth") is not None:
            row.depths[info["tree_depth"]] += 1
        if o["engine"] == "load":
            row.load[o["opcode"]] += 1
        elif o["engine"] == "flow":
            row.flow[o["opcode"]] += 1
        row.cycles.append(o["cycle"])
    rounds = []
    for r in sorted(by_round):
        row = by_round[r]
        cyc = sorted(row.cycles)
        rounds.append(
            {
                "round": r,
                "depth": row.depths.most_common(1)[0][0] if row.depths else None,
                "load_ops": dict(row.load),
                "flow_ops": dict(row.flow),
                "span": [cyc[0], cyc[-1]] if cyc else None,
                "middle_80pct": [cyc[len(cyc) // 10], cyc[(9 * len(cyc)) // 10]] if cyc else None,
            }
        )
    windows = []
    for start in range(0, n, window):
        part = cycles[start : start + window]
        w = len(part)
        windows.append(
            {
                "start": start,
                "bundles": w,
                "flow_used": sum(c["flow"] for c in part),
                "flow_slack": w - sum(c["flow"] for c in part),
                "load_used": sum(c["load"] for c in part),
                "load_slack": 2 * w - sum(c["load"] for c in part),
            }
        )
    return {
        "cycles": n,
        "totals": totals,
        "floors": {
            "load": math.ceil(totals["load"] / 2),
            "flow": totals["flow"],
            "alu": math.ceil(totals["alu"] / 12),
            "valu": math.ceil(totals["valu"] / 6),
        },
        "rounds": rounds,
        "windows": windows,
    }


# Per dispatched group at a depth-3 gather site, from the native-chain rung (proved, 4 groups):
# LOAD 0.75 (table share) for the 8 gathers; FLOW 4.25 (jumps + rejoin share) for the site's
# address vselects (counted per round from the kernel); VALU 4 (keys + targets) for the address
# FMA (1); STORE 8 (record VSTOREs). ALU is unchanged (the 8 XORs move into the cases).
DISPATCH = {"load": 0.75, "flow": 4.25, "valu": 4.0, "store": 8.0}
REMOVED = {"load": 8.0, "valu": 1.0}


def floors_of(totals):
    return {e: math.ceil(totals[e] / CAPS[e]) for e in ENGINES}


def estimate(result, groups=32, depth=3):
    """Best number of depth-`depth` gather groups to dispatch, and the binding floor after.

    Greedy over the depth-3 rounds, latest first (the drain has the FLOW slack): a group is
    added while its net FLOW fits the FLOW slack of the windows its round occupies (middle
    80% of its ops) and while it lowers the binding floor max(LOAD/2, FLOW, ALU/12, VALU/6,
    STORE/2). An upper estimate: it ignores latency, scratch and code placement.
    """
    totals = dict(result["totals"])
    now = max(floors_of(totals).values())
    best = {"groups": 0, "floor": now, "per_round": {}}
    chosen = defaultdict(int)
    sites = []
    for r in result["rounds"]:
        loads = r["load_ops"].get("vload", 0)
        if r["depth"] == depth and loads >= 8 * groups:
            lo, hi = r["middle_80pct"]
            slack = sum(
                w["flow_slack"] for w in result["windows"] if w["start"] + w["bundles"] > lo and w["start"] <= hi
            )
            removed_flow = r["flow_ops"].get("vselect", 0) / groups
            sites.append((r["round"], slack, removed_flow))
    sites.sort(key=lambda x: -x[0])
    for rnd, slack, removed_flow in sites:
        net_flow = DISPATCH["flow"] - removed_flow
        used = 0.0
        for _ in range(groups):
            if net_flow > 0 and used + net_flow > slack:
                break
            trial = dict(totals)
            trial["load"] += DISPATCH["load"] - REMOVED["load"]
            trial["flow"] += net_flow
            trial["valu"] += DISPATCH["valu"] - REMOVED["valu"]
            trial["store"] += DISPATCH["store"]
            if max(floors_of(trial).values()) > max(floors_of(totals).values()):
                break
            totals, used = trial, used + net_flow
            chosen[rnd] += 1
    after = max(floors_of(totals).values())
    return {
        "sites": [{"round": r, "flow_slack": s, "removed_flow_per_group": round(f, 2)} for r, s, f in sites],
        "chosen_groups": dict(chosen),
        "binding_floor_now": now,
        "binding_floor_after": after,
        "floor_gain": now - after,
        "floors_after": floors_of(totals),
    }


def scenarios(result, groups=32):
    """Gain if dispatch could take every depth-3 gather group, for hypothetical other floors.

    `other` is the largest of the FLOW, ALU and VALU floors after other levers; LOAD stays as
    measured. Dispatching g groups moves LOAD by -7.25 g and FLOW by +1.25 g (net of 3
    removed vselects), VALU +3 g (ALU and VALU are taken as below `other`). The best g
    balances the LOAD and FLOW floors.
    """
    load = result["totals"]["load"]
    out = []
    for flow_floor in (result["totals"]["flow"], 840, 820, 800, 780):

        def floor(g, flow_floor=flow_floor):
            return max(math.ceil((load - 7.25 * g) / 2), math.ceil(flow_floor + 1.25 * g))

        best = min((floor(g), g) for g in range(0, 2 * groups + 1))  # 2 depth-3 rounds x 32 groups
        now = floor(0)
        out.append(
            {
                "flow_floor_after_levers": flow_floor,
                "load_floor": math.ceil(load / 2),
                "best_groups": best[1],
                "floor_now": now,
                "floor_with_dispatch": best[0],
                "gain": now - best[0],
            }
        )
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("kernel", type=Path)
    ap.add_argument("sched", type=Path)
    ap.add_argument("--window", type=int, default=32)
    ap.add_argument("--json", type=Path)
    args = ap.parse_args()
    if args.window < 1:
        ap.error("--window must be positive")
    kernel = json.loads(args.kernel.read_text())
    sched = json.loads(args.sched.read_text())
    result = census(kernel["instrs"], sched, args.window)
    result["estimate"] = estimate(result)
    result["scenarios"] = scenarios(result)
    print(f"{result['cycles']} cycles; issues {result['totals']}; floors {result['floors']}")
    for r in result["rounds"]:
        print(
            f"  round {r['round']:2} depth {r['depth']}  span {r['span']}  mid80 {r['middle_80pct']}  "
            f"LOAD {r['load_ops']}  FLOW {r['flow_ops']}"
        )
    flow_free = [w for w in result["windows"] if w["flow_slack"]]
    print(
        f"  windows of {args.window}: FLOW slack in {len(flow_free)} of {len(result['windows'])}: "
        + ", ".join(f"{w['start']}:{w['flow_slack']}" for w in flow_free)
    )
    e = result["estimate"]
    print(f"  depth-3 gather sites: {e['sites']}")
    print(
        f"  greedy dispatch: groups {e['chosen_groups'] or 0}; binding floor {e['binding_floor_now']} -> "
        f"{e['binding_floor_after']} (gain {e['floor_gain']}); floors after {e['floors_after']}"
    )
    for sc in result["scenarios"]:
        print(
            f"  if FLOW floor were {sc['flow_floor_after_levers']} (arith below it): LOAD floor {sc['load_floor']}, "
            f"best {sc['best_groups']} groups, floor {sc['floor_now']} -> {sc['floor_with_dispatch']} "
            f"(gain {sc['gain']})"
        )
    if args.json:
        args.json.write_text(json.dumps(result, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
