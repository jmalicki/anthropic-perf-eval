"""Does the CP-SAT ALAP cap built from one schedule (the hint) exclude another (the target)?

The whole-program CP-SAT model can opt into capping each op's latest cycle at its hint cycle + K
(`--cpsat-greedy-alap-slack`; this checker uses the historical value 15). That cap is a heuristic restriction, not a
dominance argument. This script answers, from two scheduler output JSONs on the SAME op graph,
whether a target schedule lies inside the cap built from the hint: an op whose target cycle is
later than its hint cycle + K excludes the target from the capped model.

Only the cap is checked here (pure arithmetic, no solve). The other domain restrictions
(energetic ASAP/ALAP, declared symmetry rows) are checked by fixing the target in the exported
model (`cpsat_fix_check.py`).

Usage:
  python3 scripts/research/cap_superset_check.py HINT.ssa.json TARGET.ssa.json [--slack 15]
"""

from __future__ import annotations

import argparse
import json
from collections import Counter


def op_cycles(path: str) -> tuple[dict[int, int], int, dict[int, dict]]:
    with open(path) as f:
        d = json.load(f)
    cyc = {}
    info = {}
    for op in d["ssa_ops"]:
        if op.get("cycle") is None:
            continue
        cyc[op["id"]] = op["cycle"]
        info[op["id"]] = op
    return cyc, d["total_cycles"], info


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("hint")
    ap.add_argument("target")
    ap.add_argument("--slack", type=int, default=15)
    a = ap.parse_args()

    h, hm, hinfo = op_cycles(a.hint)
    t, tm, tinfo = op_cycles(a.target)
    common = sorted(set(h) & set(t))
    only_h, only_t = set(h) - set(t), set(t) - set(h)
    # Same op graph check: ids and opcodes must agree.
    mismatched = [i for i in common if hinfo[i]["opcode"] != tinfo[i]["opcode"] or hinfo[i]["dest"] != tinfo[i]["dest"]]
    print(
        f"hint makespan {hm}, target makespan {tm}; ops: {len(common)} common, "
        f"{len(only_h)} hint-only, {len(only_t)} target-only, {len(mismatched)} opcode/dest mismatches"
    )
    deltas = [t[i] - h[i] for i in common]
    late = [i for i in common if t[i] > h[i] + a.slack]
    early = sum(1 for d in deltas if d < 0)
    print(
        f"target - hint cycle: min {min(deltas)}, max {max(deltas)}, "
        f"{early} ops earlier, {sum(1 for d in deltas if d == 0)} same, {sum(1 for d in deltas if d > 0)} later"
    )
    print(f"ops the cap hint+{a.slack} excludes: {len(late)}")
    if late:
        by_group = Counter(tinfo[i]["source_info"].get("group") for i in late)
        by_round = Counter(tinfo[i]["source_info"].get("round") for i in late)
        print("  by group:", dict(sorted(by_group.items(), key=lambda kv: (kv[0] is None, kv[0]))))
        print("  by round:", dict(sorted(by_round.items(), key=lambda kv: (kv[0] is None, kv[0]))))
        need = max(t[i] - h[i] for i in late)
        print(f"  smallest slack that admits the target: {need}")
    hist = Counter(min(max(d // 10 * 10, -60), 60) for d in deltas)
    print("histogram of (target - hint), buckets of 10 (clipped at +-60):", dict(sorted(hist.items())))


if __name__ == "__main__":
    main()
