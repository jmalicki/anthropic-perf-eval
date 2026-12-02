"""Hint an exported model with another greedy schedule of the SAME op graph (scheduler JSON).

The scheduler JSON's ssa_ops give each op's cycle; it does not list whole shifts
(`shifted_alu_cycles` holds split shifts only). Shift and select decisions are recovered from the
lowered ops through scratch addresses (`vreg_to_addr`):
- a shiftable vector op is shifted when scalar-ALU lowered ops write its destination's words
  (8 lanes at its cycle, or the split-shift lane cycles listed in `shifted_alu_cycles`);
- a SelectChoice is on the multiply-add path when no flow op writes its destination at its cycle.
Writes a copy of the model with those primary values as the hint (c, shift, lanes, select
literal, fma_cycle); auxiliaries are left for CP-SAT (use cpsat_plain.py --complete-hint).

Usage: hint_from_schedule.py MODEL.pb SCHED.json OUT.pb
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(__file__))
from cpsat_proto_ops import index_ops, load_model, save_model, select_fma_literals  # noqa: E402


def main() -> None:
    model_path, sched_path, out = sys.argv[1:4]
    m = load_model(model_path)
    ops, names = index_ops(m)
    sel = select_fma_literals(m)
    with open(sched_path) as f:
        d = json.load(f)
    ssa = d["ssa_ops"]
    addr = {}
    for k, a in d["vreg_to_addr"].items():
        mm = re.match(r"VReg \{ id: (\d+), width: (\w+) \}", k)
        if mm:
            addr[int(mm[1])] = a
    writes = defaultdict(set)  # (cycle, engine) -> scratch addresses written
    for op in d["ops"]:
        for w in op.get("writes") or []:
            writes[op["cycle"], op["engine"]].add(w)
    split = {int(k): v for k, v in d.get("shifted_alu_cycles", {}).items()}
    hint = {}
    nshift = nfma = nunk = 0
    for idx, ov in ops.items():
        op = ssa[idx]
        c = op.get("cycle")
        if c is None or ov.c is None:
            continue
        hint[ov.c] = c
        dest = op.get("dest") or ""
        vid = int(dest[1:].split("_")[0]) if dest.startswith("v") and dest[1:].split("_")[0].isdigit() else None
        base = addr.get(vid)
        if ov.shift is not None:
            lanes = None
            if op["id"] in split:
                lanes = split[op["id"]]
            elif base is not None and all(base + k in writes[c, "alu"] for k in range(8)):
                lanes = [c] * 8
            hint[ov.shift] = int(lanes is not None)
            nshift += lanes is not None
            for v, lc in zip(ov.lanes, lanes or [c] * len(ov.lanes)):
                hint[v] = lc
        if idx in sel:
            on_flow = base is not None and base in writes[c, "flow"]
            if base is None:
                nunk += 1
            val = 0 if on_flow else 1
            nfma += val
            lit = sel[idx]
            if lit >= 0:
                hint[lit] = val
            else:
                hint[-lit - 1] = 1 - val
            fv = names.get(f"fma_cycle_{idx}")
            if fv is not None:
                hint[fv] = c + 1
    hint[names["makespan"]] = d["total_cycles"]
    del m.solution_hint.vars[:]
    del m.solution_hint.values[:]
    for v in sorted(hint):
        m.solution_hint.vars.append(v)
        m.solution_hint.values.append(hint[v])
    save_model(m, out)
    print(
        f"hint from {sched_path}: makespan {d['total_cycles']}, {nshift} shifted (JSON says "
        f"{d.get('valu_shifted')}), {nfma} selects on multiply_add ({nunk} without an address), "
        f"{len(hint)} hinted variables; wrote {out}"
    )


if __name__ == "__main__":
    main()
