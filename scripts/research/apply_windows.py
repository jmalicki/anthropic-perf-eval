"""Coarse -> fine: restrict an exported fine model to the op windows of a Stage C plan.

Each op of block b gets the window [S_b - margin, E_b + margin] (cycles) on its issue cycle and
lane cycles; the window is intersected with the variable's domain. This replaces the greedy
ALAP cap (H) by a window centred on CP-SAT's own coarse plan (also H; see
docs/research/cpsat-search-diagnosis.md section 3). Hint values outside the new domains are
dropped (partial hint, CP-SAT completes it).

Also: `edges` counts the ops of a fine solution whose cycle sits on its window's edge, the signal
that the window binds and must be re-centred.

Usage:
  uv run python scripts/research/apply_windows.py restrict FINE.pb SCHED.json COARSE.json \
      --margin 16 --out FINE_W.pb
  uv run python scripts/research/apply_windows.py edges FINE_W.pb SOLUTION.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from coarse_stage import Instance  # noqa: E402
from cpsat_proto_ops import index_ops, load_model, save_model  # noqa: E402


def restrict(a) -> None:
    m = load_model(a.fine)
    ops, names = index_ops(m)
    with open(a.sched) as f:
        inst = Instance(json.load(f), None)
    with open(a.coarse) as f:
        plan = json.load(f)["blocks"]
    win = {}
    for idx, ov in ops.items():
        blk = str(inst.block_of[idx])
        if blk not in plan:
            continue
        s, e = plan[blk]
        win[idx] = (s - a.margin, e + a.margin)
    narrowed = emptied = 0
    for idx, (lo, hi) in win.items():
        ov = ops[idx]
        kinds = a.vars.split(",")
        vs = (
            ([ov.c] if "c" in kinds else [])
            + (ov.lanes if "lanes" in kinds else [])
            + ([ov.completion] if "completion" in kinds and ov.completion is not None else [])
        )
        for v in vs:
            if v is None:
                continue
            d = list(m.variables[v].domain)
            nd = []
            for i in range(0, len(d), 2):
                x, y = max(d[i], lo), min(d[i + 1], hi)
                if x <= y:
                    nd += [x, y]
            if not nd:
                emptied += 1
                nd = d  # keep the variable satisfiable; report it
            if nd != d:
                narrowed += 1
            del m.variables[v].domain[:]
            m.variables[v].domain.extend(nd)
    keep_v, keep_x, dropped = [], [], 0
    for v, x in zip(m.solution_hint.vars, m.solution_hint.values):
        d = m.variables[v].domain
        if any(d[i] <= x <= d[i + 1] for i in range(0, len(d), 2)):
            keep_v.append(v)
            keep_x.append(x)
        else:
            dropped += 1
    del m.solution_hint.vars[:]
    del m.solution_hint.values[:]
    m.solution_hint.vars.extend(keep_v)
    m.solution_hint.values.extend(keep_x)
    save_model(m, a.out)
    with open(a.out + ".windows.json", "w") as f:
        json.dump({str(k): v for k, v in win.items()}, f)
    print(
        f"windows on {len(win)} of {len(ops)} ops (margin {a.margin}); {narrowed} domains narrowed, "
        f"{emptied} would be empty (left unchanged); hint: {dropped} values dropped, {len(keep_v)} kept"
    )


def edges(a) -> None:
    m = load_model(a.fine)
    ops, _ = index_ops(m)
    with open(a.fine + ".windows.json") as f:
        win = {int(k): v for k, v in json.load(f).items()}
    with open(a.solution) as f:
        sol = json.load(f)
    lo_edge = hi_edge = 0
    for idx, (lo, hi) in win.items():
        c = sol[ops[idx].c]
        lo_edge += c <= lo
        hi_edge += c >= hi
    print(f"ops at the window's lower edge: {lo_edge}, upper edge: {hi_edge} (of {len(win)})")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("restrict")
    r.add_argument("fine")
    r.add_argument("sched")
    r.add_argument("coarse")
    r.add_argument("--margin", type=int, default=16)
    r.add_argument("--vars", default="c,lanes", help="variable kinds to window: c,lanes,completion")
    r.add_argument("--out", required=True)
    e = sub.add_parser("edges")
    e.add_argument("fine")
    e.add_argument("solution")
    a = ap.parse_args()
    restrict(a) if a.cmd == "restrict" else edges(a)


if __name__ == "__main__":
    main()
