"""Where the greedy loses on an overlap-heavy graph: per-window engine occupancy, per-site waits.

    uv run python -m scripts.research.nwa_greedy_losses CONTROL.kernel.json VARIANT.kernel.json
        [--variant-ssa VARIANT.ssa.json[.gz]] [--window 32]

For each kernel (both are straight-line tapes of the same problem) it reports, per window of W
bundles: FLOW, STORE and LOAD slots busy and arithmetic lanes idle. For each child-select site
(R4 and R15, every group) it reports the cycle of the site's child select and its wait after the
site's branch bits are ready (the last parity anchor its select reads), and per group the cycle of
the group's last round-15 hash op (its completion). With ``--variant-ssa`` it also prints the
scheduler's peak live scratch. Input for the CP-SAT workers: which windows and groups the greedy
loses in, compared with the control.
"""

from __future__ import annotations

import argparse
import gzip
import json
from collections import Counter, defaultdict
from pathlib import Path

from scripts.research.child_select_consumer import Trace, instance

ROUNDS = (4, 15)


def windows(program, width):
    out = []
    for a in range(0, len(program), width):
        chunk = program[a : a + width]
        n = len(chunk)
        flow = sum(len(b.get("flow", ())) for b in chunk)
        store = sum(len(b.get("store", ())) for b in chunk)
        load = sum(len(b.get("load", ())) for b in chunk)
        lanes = sum(len(b.get("alu", ())) + 8 * len(b.get("valu", ())) for b in chunk)
        out.append(
            {
                "start": a,
                "flow": f"{flow}/{n}",
                "store": f"{store}/{2 * n}",
                "load": f"{load}/{2 * n}",
                "idle_lanes": 60 * n - lanes,
            }
        )
    return out


def sites(trace: Trace):
    g = trace.m.g
    rows = []
    for rnd in ROUNDS:
        for group in range(32):
            try:
                inside, roots, ends, live, sinks = trace.slice_nodes(rnd, group)
            except TypeError:
                continue
            selects = [instance(g, n)[1] for n in inside if g.kind[n] == "flow" and instance(g, n)]
            if not selects:
                continue
            ready = 0
            for n in inside:
                for p, _ in g.preds[n]:
                    role = trace.roles.get(p)
                    if role and role[0] == "parity":
                        ready = max(ready, g.info[p][5][0] + 1)
            rows.append(
                {
                    "round": rnd,
                    "group": group,
                    "select": max(selects),
                    "bits_ready": ready,
                    "wait": max(selects) - ready,
                }
            )
    return rows


def completion(trace: Trace):
    g = trace.m.g
    done = defaultdict(int)
    for (label, r, lane), n in trace.anchor.items():
        if r == 15:
            done[lane // 8] = max(done[lane // 8], g.info[n][5][0])
    return dict(done)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("control", type=Path)
    ap.add_argument("variant", type=Path)
    ap.add_argument("--variant-ssa", type=Path)
    ap.add_argument("--window", type=int, default=32)
    ap.add_argument("--json", type=Path)
    args = ap.parse_args()
    out = {}
    for name, path in (("control", args.control), ("variant", args.variant)):
        t = Trace(path)
        s = sites(t)
        out[name] = {
            "cycles": len(t.program),
            "windows": windows(t.program, args.window),
            "sites": s,
            "completion": completion(t),
        }
    if args.variant_ssa:
        opener = gzip.open if args.variant_ssa.suffix == ".gz" else open
        with opener(args.variant_ssa, "rt") as f:
            ssa = json.load(f)
        out["variant"]["peak_live_words"] = ssa.get("peak_live_words")
    c, v = out["control"], out["variant"]
    print(f"cycles: control {c['cycles']}, variant {v['cycles']}; variant peak scratch {v.get('peak_live_words')}")
    print("window | control FLOW STORE LOAD idle | variant FLOW STORE LOAD idle")
    for a, b in zip(c["windows"], v["windows"] + [{}] * max(0, len(c["windows"]) - len(v["windows"]))):
        print(
            f"{a['start']:5} | {a['flow']:>6} {a['store']:>7} {a['load']:>7} {a['idle_lanes']:5} | "
            f"{b.get('flow', '')!s:>6} {b.get('store', '')!s:>7} {b.get('load', '')!s:>7} {b.get('idle_lanes', '')!s:>5}"
        )
    for extra in v["windows"][len(c["windows"]) :]:
        print(
            f"{extra['start']:5} | {'':>6} {'':>7} {'':>7} {'':>5} | {extra['flow']:>6} {extra['store']:>7} "
            f"{extra['load']:>7} {extra['idle_lanes']:5}"
        )
    waits = {name: Counter() for name in ("control", "variant")}
    for name in ("control", "variant"):
        for r in out[name]["sites"]:
            waits[name][r["round"]] += r["wait"]
    print("total select wait after bits ready, by round:", {k: dict(v) for k, v in waits.items()})
    late = sorted(((v["completion"][g] - c["completion"].get(g, 0), g) for g in v["completion"]), reverse=True)
    print("groups finishing later than in the control (delta, group):", late[:10])
    if args.json:
        args.json.write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
