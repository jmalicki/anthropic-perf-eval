"""Map a time-indexed relaxation schedule (ti_ip_sweep --save-schedules) onto an exported model's
primary variables, as a partial assignment for fix_solution_check.py.

Input schedule: {ssa op id: [{cycle, encoding, lanes}, ...]}; encodings valu / alu-shift / flow /
fma / load / add_imm / alu-derive / eliminated / alu / store / none; a shifted op has one entry per
cycle with its lane count. Model op index = position in the greedy JSON's ssa_ops (barriers out).

Mapped: c{idx} (non-shifted ops: the cycle), shift_{idx}, alu_c{idx}_{lane} (lane counts expanded in
cycle order, lane 0 first: valid under sorted lanes), the select literal (fma or not) and ConstChoice
literals (binary const_choice_{idx}: 1 = add_imm; N-way const_choice_enc_{idx}_{i} by the op's
const_encodings order, alu-derive -> the first ALU encoding). Not mapped (left to CP-SAT): a shifted
op's c and completion, fma_cycle, CSE-sub literals ("eliminated"), scratch auxiliaries.

Usage: ti_schedule_to_assign.py MODEL.pb GREEDY.json SCHEDULE.json OUT.json
"""

from __future__ import annotations

import json
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(__file__))
from cpsat_proto_ops import index_ops, load_model, select_fma_literals  # noqa: E402


def main() -> None:
    model_path, greedy_path, sched_path, out = sys.argv[1:5]
    m = load_model(model_path)
    ops, names = index_ops(m)
    sel = select_fma_literals(m)
    ssa = [o for o in json.load(open(greedy_path))["ssa_ops"] if o["engine"] != "barrier"]
    sched = json.load(open(sched_path))
    if "schedule" in sched and isinstance(sched["schedule"], dict):
        sched = sched["schedule"]
    vn = [v.name for v in m.variables]
    assign: dict[str, int] = {}
    skipped = Counter()
    for idx, op in enumerate(ssa):
        ent = sched.get(str(op["id"]))
        if not ent:
            skipped["no entry"] += 1
            continue
        encs = {e["encoding"] for e in ent}
        ov = ops.get(idx)
        if "alu-shift" in encs:
            if ov is None or ov.shift is None:
                skipped["shift on non-shiftable"] += 1
                continue
            assign[vn[ov.shift]] = 1
            lanes = []
            for e in sorted(ent, key=lambda e: e["cycle"]):
                lanes += [e["cycle"]] * int(e.get("lanes") or 0)
            if len(lanes) != len(ov.lanes):
                skipped["lane count mismatch"] += 1
                continue
            for v, cyc in zip(ov.lanes, lanes):
                assign[vn[v]] = cyc
            continue
        if len(ent) != 1:
            skipped["several cycles, not shifted"] += 1
            continue
        cyc, enc = ent[0]["cycle"], ent[0]["encoding"]
        if enc in ("eliminated", "none"):
            skipped[f"{enc} (left free)"] += 1
            continue
        if ov is not None and ov.c is not None:
            assign[vn[ov.c]] = cyc
        if ov is not None and ov.shift is not None:
            assign[vn[ov.shift]] = 0
        if idx in sel and enc in ("fma", "flow"):
            lit = sel[idx]
            fma = 1 if enc == "fma" else 0
            if lit >= 0:
                assign[vn[lit]] = fma
            else:
                assign[vn[-lit - 1]] = 1 - fma
        if f"const_choice_{idx}" in names:
            assign[f"const_choice_{idx}"] = 1 if enc == "add_imm" else 0
        elif f"const_choice_enc_{idx}_0" in names:
            alts = [a["enc"] for a in op.get("const_encodings") or []]
            want = {"load": "load", "add_imm": "add_imm", "alu-derive": "alu"}.get(enc)
            if want in alts:
                k = alts.index(want)
                for i in range(len(alts)):
                    assign[f"const_choice_enc_{idx}_{i}"] = int(i == k)
            else:
                skipped[f"const encoding {enc}"] += 1
    json.dump({"assign": assign, "skipped": dict(skipped)}, open(out, "w"))
    print(f"{len(assign)} values mapped; skipped {dict(skipped)}; wrote {out}")


if __name__ == "__main__":
    main()
