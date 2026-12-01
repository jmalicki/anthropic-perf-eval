"""Stage 1 feature literals priced by VALID window rows (head/tail per engine).

    uv run python -m scripts.research.stage1_features rows SSA.json [--depth 16]
    uv run python -m scripts.research.stage1_features calibrate --out table.json   (builds: needs a slot)
    uv run python -m scripts.research.stage1_features solve table.json [--top 8]
    uv run python -m scripts.research.stage1_features check table.json SSA.json --literals HR,PI,...

Every optional feature is a Boolean literal (user rulings 2026-12-01: choices belong to
CP-SAT; only dominated options may be removed):

* global: HR header-read, PI pointer-increments, FOLD hash-tail-fold, CP cached-pair
  broadcast, VC vector-constants (global for now; NW-B's per-constant literals plug in
  as offers later), CF child-first packet layout;
* per site: o[r, g] overlap at round r in {4, 15}, group g (W8, #287), each implying CF.

The objective is a VALID lower bound on cycles for the chosen op graph, nothing measured
from a schedule. For an op of engine e with longest-path head h (edges into it from the
program start) and tail q, every schedule issues it in [h, T - 1 - q]; so for any (t, u)
the ops with head >= t and tail >= u of engine e need ceil(n / cap_e) cycles inside
[t, T - 1 - u]:

    cap_e * (T - t - u) >= n_e(t, u)

for e in ALU (12), LOAD (2), STORE (2), FLOW (1), the non-shiftable VALU ops multiply_add
and vbroadcast (6), and pooled arithmetic lanes (ALU + 8 x VALU, 60). Shiftable VALU ops
appear only in the pooled row (a split shift can put them on the ALU), and choice ops
(SelectChoice, ConstChoice) in no row (they may take any of their engines). Edges are the
SSA RAW edges at latency 1 (memory edges are left out: fewer edges, weaker but valid).
Heads and tails are capped at --depth; deeper ops count in every row they qualify for.

Calibration: the row counts of probe builds. A literal's coefficient is
rows(base + literal) - rows(base); an interaction literal (AND of two) gets
rows(both) - rows(a) - rows(b) + rows(base). Overlap sites are calibrated per round from
one-site probes and assumed identical across groups of that round (the groups' sub-DAGs
are isomorphic); `check` measures how far a built plan's rows are from the prediction.
The model is exact where the calibration is additive and says so where it is not.

Greedy-achievable estimates (measured placements, idle-FLOW windows) are NOT rows here:
they predict the greedy, they do not bound the problem.
"""

from __future__ import annotations

import argparse
import collections
import itertools
import json
import math
from pathlib import Path

CAP = {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1, "arith": 60, "cert": 60}
FIXED_VALU = {"multiply_add", "vbroadcast"}
CHOICE = {"select_choice", "const_choice"}
GLOBALS = ["HR", "PI", "FOLD", "CP", "VC", "CF"]
SITES = [(r, g) for r in (4, 15) for g in range(32)]
PAIRS = [tuple(p) for p in itertools.combinations(["HR", "PI", "FOLD", "CP", "VC"], 2)]


# ---------------------------------------------------------------------------- rows


def graph_rows(ssa: dict, depth: int = 16) -> dict[str, int]:
    """Row counts n_e(t, u) of a scheduler JSON's SSA program, keyed "e:t:u"."""
    ops = sorted(ssa["ssa_ops"], key=lambda o: o["id"])
    head: dict[int, int] = {}
    for o in ops:
        head[o["id"]] = max((head[p] + 1 for p in o.get("dep_ids", []) if p in head), default=0)
    children = collections.defaultdict(list)
    for o in ops:
        for p in o.get("dep_ids", []):
            children[p].append(o["id"])
    tail: dict[int, int] = {}
    for o in reversed(ops):
        tail[o["id"]] = max((tail[c] + 1 for c in children[o["id"]]), default=0)
    rows: collections.Counter = collections.Counter()
    for o in ops:
        if o["opcode"] in CHOICE:
            continue
        e = o["engine"]
        weight = {"alu": 1, "valu": 8}.get(e, 0)
        fixed = e if e != "valu" else ("valu" if o["opcode"] in FIXED_VALU else None)
        h, q = min(head[o["id"]], depth), min(tail[o["id"]], depth)
        for t in range(h + 1):
            for u in range(q + 1):
                if fixed:
                    rows[f"{fixed}:{t}:{u}"] += 1
                if weight:
                    rows[f"arith:{t}:{u}"] += weight
    return dict(rows)


def certificate_row(kernel_path: str, width: int = 6) -> dict[str, int]:
    """The dag_windows row of a built probe: work lanes + certified head and tail idle lanes
    (scripts.research.endpoint_fill, LP duals checked in integers), as row "cert:0:0" with
    capacity 60: 60 * T >= work + idle_head + idle_tail holds for every schedule of that
    graph. As a literal coefficient it is a calibrated prediction for other graphs, checked
    by `check` (the idle certificate is not additive in general)."""
    from scripts.research.endpoint_fill import LaneDag, load_ops, price

    r = price(LaneDag.build(load_ops(kernel_path)), width)
    return {"cert:0:0": r["work_lanes"] + r["head_idle"] + r["tail_idle"]}


def row_bound(rows: dict[str, int]) -> tuple[int, str]:
    """max over rows of t + u + ceil(n / cap): the valid floor and its binding row."""
    best = (0, "")
    for key, n in rows.items():
        e, t, u = key.split(":")
        best = max(best, (int(t) + int(u) + math.ceil(n / CAP[e]), key))
    return best


def load_json(path):
    import gzip

    p = Path(path)
    return json.loads(gzip.decompress(p.read_bytes()) if p.suffix == ".gz" else p.read_text())


# ---------------------------------------------------------------------------- table


def literal_name(lit) -> str:
    return lit if isinstance(lit, str) else f"o:{lit[0]}:{lit[1]}"


def table_from_probes(probes: dict[str, dict[str, int]]) -> dict:
    """probes: name -> rows. Required names: base, each GLOBAL, 'site:4', 'site:15'
    (one overlap site with CF), and 'A+B' for each PAIR. Returns coefficient table."""
    base = probes["base"]
    keys = set(base)
    for r in probes.values():
        keys |= set(r)

    def diff(a, b):
        return {k: a.get(k, 0) - b.get(k, 0) for k in keys if a.get(k, 0) != b.get(k, 0)}

    coef = {g: diff(probes[g], base) for g in GLOBALS if g in probes}
    for r in (4, 15):
        if f"site:{r}" in probes:
            # The probe has CF on as well: subtract CF to get the site's own delta.
            cf = probes.get("CF", base)
            coef[f"site:{r}"] = diff(probes[f"site:{r}"], cf)
    inter = {}
    for a, b in PAIRS:
        name = f"{a}+{b}"
        if name in probes and a in probes and b in probes:
            d = {k: probes[name].get(k, 0) - probes[a].get(k, 0) - probes[b].get(k, 0) + base.get(k, 0)
                 for k in keys}
            d = {k: v for k, v in d.items() if v}
            if d:
                inter[name] = d
    return {"base": base, "coef": coef, "interactions": inter}


def predict(table: dict, literals: set, sites: list) -> dict[str, int]:
    rows = collections.Counter(table["base"])
    for g in literals:
        for k, v in table["coef"].get(g, {}).items():
            rows[k] += v
    for name, d in table["interactions"].items():
        a, b = name.split("+")
        if a in literals and b in literals:
            for k, v in d.items():
                rows[k] += v
    for r, _ in sites:
        for k, v in table["coef"].get(f"site:{r}", {}).items():
            rows[k] += v
    return dict(rows)


# ---------------------------------------------------------------------------- model


def solve(table: dict, top: int = 8, fix: dict | None = None, timeout: float = 10.0) -> list[dict]:
    """Minimise the valid row bound over all literals; return the `top` best distinct
    assignments (no-good cuts exclude ones already returned: dominated by construction)."""
    from ortools.sat.python import cp_model

    rows_keys = sorted(set(table["base"]) | {k for c in table["coef"].values() for k in c}
                       | {k for d in table["interactions"].values() for k in d})
    results = []
    cuts = []
    for _ in range(top):
        m = cp_model.CpModel()
        x = {g: m.NewBoolVar(g) for g in GLOBALS}
        o = {s: m.NewBoolVar(literal_name(s)) for s in SITES}
        for s in SITES:
            m.AddImplication(o[s], x["CF"])  # overlap needs child-first packets
        andv = {}
        for name in table["interactions"]:
            a, b = name.split("+")
            v = m.NewBoolVar(name)
            m.AddMultiplicationEquality(v, [x[a], x[b]])
            andv[name] = v
        for g, val in (fix or {}).items():
            m.Add(x[g] == int(val))
        T = m.NewIntVar(0, 100_000, "T")
        for key in rows_keys:
            e, t, u = key.split(":")
            expr = table["base"].get(key, 0)
            expr += sum(table["coef"].get(g, {}).get(key, 0) * x[g] for g in GLOBALS)
            expr += sum(table["coef"].get(f"site:{r}", {}).get(key, 0) * o[(r, gg)] for r, gg in SITES)
            expr += sum(d.get(key, 0) * andv[n] for n, d in table["interactions"].items())
            m.Add(CAP[e] * (T - int(t) - int(u)) >= expr)
        for cut in cuts:
            m.AddBoolOr([x[g].Not() if cut["g"][g] else x[g] for g in GLOBALS]
                        + [o[s].Not() if s in cut["s"] else o[s] for s in SITES])
        m.Minimize(T)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.max_time_in_seconds = timeout
        status = solver.Solve(m)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            break
        g = {k: bool(solver.Value(v)) for k, v in x.items()}
        s = {k for k, v in o.items() if solver.Value(v)}
        lits = {k for k, v in g.items() if v}
        bound, row = row_bound(predict(table, lits, sorted(s)))
        results.append({"globals": sorted(lits), "sites": sorted(s), "bound": bound, "binding_row": row,
                         "optimal": status == cp_model.OPTIMAL})
        cuts.append({"g": g, "s": s})
    return results


# Probe option deltas on the 902/895 plan (W8 overlap sites: [round, group, 2], child-first).
DELTAS = {
    "HR": {"append": ["header-read"]},
    "PI": {"append": ["pointer-increments"]},
    "FOLD": {"append": ["hash-tail-fold"]},
    "CP": {"set": {"cached_pair_high": "broadcast"}},
    "VC": {"append": ["vector-constants"]},
    "CF": {"set": {"packet_layout": "child-first"}},
}
APPEND_ORDER = ["vector-constants", "hash-tail-fold", "header-read", "pointer-increments"]


def probe_options(base: dict, globals_: list[str], sites: list[tuple[int, int]]) -> dict:
    opts = json.loads(json.dumps(base))
    rules = []
    for g in globals_:
        d = DELTAS[g]
        rules += d.get("append", [])
        opts.update(d.get("set", {}))
    if sites:
        opts.update(DELTAS["CF"]["set"])
        opts["packet_strided_selects"] = [[r, g, 2] for r, g in sites]
    rules = sorted(set(rules), key=APPEND_ORDER.index)
    opts["transform"] = list(opts.get("transform") or []) + rules
    return opts


def probe_plan() -> dict[str, tuple[list[str], list[tuple[int, int]]]]:
    plan = {"base": ([], [])}
    plan.update({g: ([g], []) for g in GLOBALS})
    plan["site:4"] = (["CF"], [(4, 30)])
    plan["site:15"] = (["CF"], [(15, 31)])
    plan.update({f"{a}+{b}": ([a, b], []) for a, b in PAIRS})
    return plan


# Built plans the table is checked against (predicted vs measured rows and bound).
CHECKS = {
    "892": (["CP", "FOLD", "HR", "PI"], [(15, g) for g in (31, 30, 26, 29, 24, 25, 27, 28)]
            + [(4, g) for g in (30, 31, 20, 24, 29, 21, 26, 0)]),
    "891-VC9": (["CP", "FOLD", "HR", "PI", "VC"], [(15, g) for g in (31, 30, 26, 29, 24, 25, 27, 28)]
                + [(4, g) for g in (30, 31, 20, 24, 29, 21, 26, 0)]),
    "two-sites-15": (["CF"], [(15, 31), (15, 30)]),
}


def calibrate(out: Path, plan_path: Path, encoding: str = "aa" + "b" * 30, depth: int = 16) -> dict:
    """Build every probe and check plan at the plan's own greedy settings (one build each),
    keep its SSA and kernel, and write the coefficient table and the check report."""
    from scripts.research.greedy_neighbourhood import build_one

    plan = json.loads(plan_path.read_text())
    base = dict(plan["build_options"], execution_contract="graded")
    out.mkdir(parents=True, exist_ok=True)
    rows, report = {}, {}
    for name, (gl, sites) in {**probe_plan(), **{f"check:{k}": v for k, v in CHECKS.items()}}.items():
        tag = name.replace(":", "_").replace("+", "_")
        r = build_one(plan, probe_options(base, gl, sites), 16, out, tag, encoding)
        if r.get("error") or r.get("invalid") or not (r.get("proved") and r.get("passed")):
            report[name] = {"error": r.get("error") or r.get("invalid") or "not proved/passed"}
            continue
        rr = graph_rows(load_json(r["scheduler_json"]), depth)
        rr.update(certificate_row(r["kernel"]))
        rows[name] = rr
        report[name] = {"cycles": r["cycles"], "lanes": r["lanes"], "transform_sites": r.get("transform_sites")}
        print(name, report[name]["cycles"], row_bound(rr), flush=True)
    table = table_from_probes({k: v for k, v in rows.items() if not k.startswith("check:")})
    for k, (gl, sites) in CHECKS.items():
        if f"check:{k}" in rows:
            pred, got = predict(table, set(gl), sites), rows[f"check:{k}"]
            report[f"check:{k}"].update(predicted_bound=row_bound(pred), measured_bound=row_bound(got),
                                        rows_off=sum(pred.get(x, 0) != got.get(x, 0) for x in set(pred) | set(got)))
    (out / "table.json").write_text(json.dumps(table))
    (out / "calibration.json").write_text(json.dumps(report, indent=1))
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("rows")
    r.add_argument("ssa", nargs="+")
    r.add_argument("--depth", type=int, default=16)
    s = sub.add_parser("solve")
    s.add_argument("table")
    s.add_argument("--top", type=int, default=8)
    c = sub.add_parser("check")
    c.add_argument("table")
    c.add_argument("ssa")
    c.add_argument("--literals", default="")
    c.add_argument("--sites", default="", help="r:g,r:g,...")
    k = sub.add_parser("calibrate", help="build the probes (needs a build slot) and write table.json")
    k.add_argument("--out", type=Path, required=True)
    k.add_argument("--plan", type=Path, default=Path("docs/studies/stage1-portable-address-902-plan.json"))
    t = sub.add_parser("table", help="build the coefficient table from probe row files")
    t.add_argument("probes", help="JSON {probe name: SSA json path}")
    t.add_argument("--out", required=True)
    t.add_argument("--depth", type=int, default=16)
    args = ap.parse_args()
    if args.cmd == "calibrate":
        print(json.dumps(calibrate(args.out, args.plan), indent=1))
        return 0
    if args.cmd == "rows":
        for p in args.ssa:
            print(p, row_bound(graph_rows(load_json(p), args.depth)))
    elif args.cmd == "table":
        spec = json.loads(Path(args.probes).read_text())
        probes = {}
        for k, v in spec.items():  # name -> SSA path, or {"ssa": path, "kernel": path}
            v = v if isinstance(v, dict) else {"ssa": v}
            probes[k] = graph_rows(load_json(v["ssa"]), args.depth)
            if v.get("kernel"):
                probes[k].update(certificate_row(v["kernel"]))
        Path(args.out).write_text(json.dumps(table_from_probes(probes)))
    elif args.cmd == "solve":
        for res in solve(json.loads(Path(args.table).read_text()), args.top):
            print(json.dumps(res))
    else:
        table = json.loads(Path(args.table).read_text())
        lits = set(filter(None, args.literals.split(",")))
        sites = [tuple(map(int, x.split(":"))) for x in filter(None, args.sites.split(","))]
        pred = predict(table, lits, sites)
        got = graph_rows(load_json(args.ssa))
        keys = set(pred) | set(got)
        off = {k: got.get(k, 0) - pred.get(k, 0) for k in keys if got.get(k, 0) != pred.get(k, 0)}
        print(json.dumps({"predicted_bound": row_bound(pred), "measured_bound": row_bound(got),
                          "rows_off": len(off), "max_abs_off": max(map(abs, off.values()), default=0)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
