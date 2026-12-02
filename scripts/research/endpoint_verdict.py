"""Startup and drain windows as fragments: native vs reference verdicts with proved bounds.

    python -m scripts.research.endpoint_verdict NATIVE.json --reference 880=P880.json 864=P864.json
        [--width 6] [--candidates c5-reassoc,header+copies+vconst+c5-reassoc]

A window fragment is the first (startup) or last (drain) ``width`` cycles of a full tape.
The quantity compared is **idle arithmetic lanes in the window** (60 lanes per cycle:
12 ALU + 6 x 8 VALU), lower is better. For each program two numbers are reported:

* ``bound``: certified lower bound on idle for *every* schedule of that program's op graph
  under the lane-relaxed window relaxation (``endpoint_fill.price``, integer-checked duals);
* ``tape``: idle actually issued by the tape in that window (a witness: a real schedule).

Verdicts (native vs reference; N in lanes, 60 lanes = one full cycle):

* ``bound vs bound``: MATCH / LOSE by N / BEAT by N between the two certificates, i.e. the
  best each op graph can possibly do in this relaxation;
* ``proved``: native's certified bound against the reference's tape. If the bound exceeds
  the reference's issued idle, native loses by at least N on **every** schedule of its graph
  (``LOSE by >= N``); otherwise no loss is proved (``not proved``);
* ``tape vs tape``: the observed idle of the two programs (sampled schedules, not bounds).

A candidate row prices the native graph after an ``endpoint_fill`` rewrite; it has a bound
but no tape (nothing was built), so only ``bound vs bound`` and ``proved`` apply.
"""

from __future__ import annotations

import argparse
import json

from scripts.research.endpoint_fill import COMBOS, LANES, WIDTH, LaneDag, apply, load_ops, price


def tape_idle(ops, width: int) -> dict[str, int]:
    last = max(o.cycle for o in ops)
    head = sum(LANES.get(o.engine, 0) for o in ops if o.cycle < width)
    tail = sum(LANES.get(o.engine, 0) for o in ops if o.cycle > last - width)
    return {"head": WIDTH * width - head, "tail": WIDTH * width - tail, "cycles": last + 1}


def compare(n: int, r: int) -> str:
    return "MATCH" if n == r else (f"LOSE by {n - r}" if n > r else f"BEAT by {r - n}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("native")
    ap.add_argument("--reference", nargs="+", required=True, help="NAME=PATH")
    ap.add_argument("--width", type=int, default=6)
    ap.add_argument("--candidates", default="")
    ap.add_argument("--json")
    args = ap.parse_args()

    progs = {}
    ops = load_ops(args.native)
    base = LaneDag.build(ops)
    progs["native"] = {"bound": price(base, args.width), "tape": tape_idle(ops, args.width)}
    for name in filter(None, args.candidates.split(",")):
        progs[f"native+{name}"] = {"bound": price(apply(base, COMBOS.get(name, [name])), args.width), "tape": None}
    refs = {}
    for item in args.reference:
        name, path = item.split("=", 1)
        rops = load_ops(path)
        refs[name] = {"bound": price(LaneDag.build(rops), args.width), "tape": tape_idle(rops, args.width)}

    rows = []
    for side, label in (("head", "startup"), ("tail", "drain")):
        for pname, p in progs.items():
            nb = p["bound"][f"{side}_idle"]
            nt = p["tape"][side] if p["tape"] else None
            for rname, r in refs.items():
                rb, rt = r["bound"][f"{side}_idle"], r["tape"][side]
                rows.append(
                    {
                        "fragment": f"{label}/window-{args.width}",
                        "native": pname,
                        "reference": rname,
                        "native_bound": nb,
                        "native_tape": nt,
                        "ref_bound": rb,
                        "ref_tape": rt,
                        "bound_vs_bound": compare(nb, rb),
                        "proved": f"LOSE by >= {nb - rt}" if nb > rt else "not proved",
                        "tape_vs_tape": compare(nt, rt) if nt is not None else "-",
                    }
                )
    print(
        f"{'fragment':18} {'native':38} {'ref':4} {'n bound':>7} {'n tape':>6} {'r bound':>7} "
        f"{'r tape':>6}  {'bound vs bound':15} {'proved':16} tape vs tape"
    )
    for x in rows:
        print(
            f"{x['fragment']:18} {x['native']:38} {x['reference']:4} {x['native_bound']:7} "
            f"{'-' if x['native_tape'] is None else x['native_tape']:>6} {x['ref_bound']:7} {x['ref_tape']:6}  "
            f"{x['bound_vs_bound']:15} {x['proved']:16} {x['tape_vs_tape']}"
        )
    if args.json:
        with open(args.json, "w") as f:
            json.dump({"width": args.width, "rows": rows}, f, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
