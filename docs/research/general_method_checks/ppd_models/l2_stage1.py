"""PPD lane 2: a compact Stage 1 relaxation that certifies branches against a threshold.

Exact problem P (the one lane 4's Stage 2, scripts/ppd/l4_stage2.py, solves; instance format of
X/stage2/instances/*.json): every site picks one alternative; every op of the picked alternative,
every reader of the site's output and every active setup op is issued at an integer cycle; unit
latency (reader >= producer + 1), op >= input ready, op >= its release; per-cycle engine capacity
minus the instance's fixed background usage; a shiftable vector op uses 1 VALU slot or 8 ALU slots
in its cycle; scratch (exact addresses) constrains it further; issue cycles <= horizon - 1.
Objective: makespan M = 1 + last issue cycle of any scheduled op (background excluded).

Stage 1 (this file) has NO time-indexed, per-site x time or lane variables. Its variables are:
  x[i,e]   one Boolean per site and alternative (granularity "site"), or
  n[C,e]   one integer per cohort and alternative (granularity "cohort");
  y[s]     one Boolean per setup without external readers;
  M        the makespan.
Rows (each is satisfied by the projection (x, y, M) of every exact solution; proofs inline):
  R0  sum_e x[i,e] = 1 (resp. sum_e n[C,e] = |C|); branch boxes / fixes / setup pins.
  R1  setup activation: y[s] = OR of the alternatives that read s (both directions are true of the
      projection, since lane 4 defines setup presence as exactly that OR); external readers: y = 1.
  R2  dependency: M >= P[i,e] when site i picks e, where P[i,e] is the longest latency-1 path from
      the ready times through alternative e and its readers, +1.  (Every op issues >= its head,
      every successor >= op + 1, and M >= last issue + 1.)
  R3  energy rows for engine sets S (arith = 8*VALU + ALU with free 8*(6-bgV) + (12-bgA) per cycle;
      VALU-only for non-shiftable vector ops; FLOW; LOAD; STORE), for start r and tail q:
          W_S(r, q) <= F_S(r, M - q),
      W = weight of the ops whose head >= r and tail >= q (all of them issue in [r, M-1-q]), F the
      free S-capacity in cycles [r, M-q).  F is a constant table indexed by M (AddElement), so the
      row adds one integer and one element constraint, no time variables.  A shiftable op weighs 8 in
      `arith` whichever way it is issued; it weighs 0 in VALU-only.  Heads and tails of a site's ops
      depend only on its own alternative, so W is linear in x (at cohort granularity: each n[C,e]
      times the minimum over members, a valid under-estimate).  Setup ops count with y and with the
      smallest tail over their possible consumers.
  R4  M <= horizon; an alternative whose path exceeds the horizon or whose reader misses a reader
      deadline is excluded (x = 0).
Scratch is dropped (dropping constraints relaxes).  So every exact solution's projection is feasible
and min M over Stage 1 <= exact optimum of every branch: a valid lower bound (schema T2/T7).

Certificates: given a branch and threshold theta (an incumbent value U), mode `strict` prunes iff
lb >= theta (no strictly better solution in the branch); `tie_preserving` prunes iff lb >= theta + 1.
lb comes only from an OPTIMAL Stage 1 solve (or INFEASIBLE = +inf); otherwise no certificate.
The heuristic priority is separate and never prunes: by default the Stage 1 optimum of the branch
plus a small tiebreak on its slack (see `priority`).
"""
from __future__ import annotations

import argparse
import collections
import itertools
import json
import math
import re
import subprocess
import sys
import time
from pathlib import Path

from ortools.sat.python import cp_model

# Exchange directory of the original experiment (CLI defaults only; not used by the checks).
X = Path(__import__("os").environ.get("PPD_EXCHANGE_DIR", "ppd_exchange"))
VEC = 8
INF = 10 ** 9

# Engine sets for energy rows: name -> (weight per op kind, free capacity per cycle from background).
#   weight(op) given (engine, shiftable).
SETS = {
    "arith": (lambda e, sh: 8 if e == "valu" else (1 if e == "alu" else 0),
              lambda cap, bg: 8 * (cap["valu"] - bg.get("valu", 0)) + (cap["alu"] - bg.get("alu", 0))),
    "valu_fixed": (lambda e, sh: 1 if (e == "valu" and not sh) else 0,
                   lambda cap, bg: cap["valu"] - bg.get("valu", 0)),
    "flow": (lambda e, sh: 1 if e == "flow" else 0, lambda cap, bg: cap["flow"] - bg.get("flow", 0)),
    "load": (lambda e, sh: 1 if e == "load" else 0, lambda cap, bg: cap["load"] - bg.get("load", 0)),
    "store": (lambda e, sh: 1 if e == "store" else 0, lambda cap, bg: cap["store"] - bg.get("store", 0)),
}


# ------------------------------------------------------------------------------------------------
# Static analysis: heads, tails, paths, energy weights per (site, alternative)
# ------------------------------------------------------------------------------------------------
def ckey(k):
    """Cohort key normalisation, identical to lane 4's l4_stage2.ckey."""
    if isinstance(k, dict):
        return json.dumps(k, sort_keys=True)
    if isinstance(k, str) and k.startswith("{"):
        return json.dumps(json.loads(k), sort_keys=True)
    return str(k)


def analyse(inst):
    T = inst["horizon"]
    caps = inst["resources"]
    inputs = inst.get("inputs", {})
    setup = inst.get("setup", {})
    setup_head = {s: d.get("release", 0) for s, d in setup.items()}
    sites = {}
    setup_consumer_tail = collections.defaultdict(list)  # setup -> [1 + tail(consumer)] per alt using it
    for site in inst["sites"]:
        sid = str(site["id"])
        readers = site.get("readers", [])
        per = {}
        for a, alt in site["alts"].items():
            ops = {op["id"]: op for op in alt["ops"]}
            head = {}

            def h(oid):
                if oid in head:
                    return head[oid]
                op = ops[oid]
                v = op.get("release", 0)
                for p in op.get("preds", []):
                    if p in ops:
                        v = max(v, h(p) + 1)
                    elif p in setup:
                        v = max(v, setup_head[p] + 1)
                    elif p in inputs:
                        v = max(v, inputs[p].get("ready", 0))
                    else:
                        raise KeyError(f"{sid}.{a}: unknown pred {p}")
                head[oid] = v
                return v

            for oid in ops:
                h(oid)
            succ = collections.defaultdict(list)
            for op in alt["ops"]:
                for p in op.get("preds", []):
                    if p in ops:
                        succ[p].append(op["id"])
            tail = {}

            def t(oid):
                if oid in tail:
                    return tail[oid]
                v = 0
                for s_ in succ[oid]:
                    v = max(v, 1 + t(s_))
                if oid == alt["out"] and readers:
                    v = max(v, 1)  # readers issue >= out + 1 and then end
                tail[oid] = v
                return v

            for oid in ops:
                t(oid)
            items = []  # (engine, shiftable, head, tail)
            for oid, op in ops.items():
                items.append((op["engine"], bool(op.get("shiftable")), head[oid], tail[oid]))
            out_head = head[alt["out"]]
            ok = True
            for r in readers:
                rh = max(r.get("release", 0), out_head + 1)
                items.append((r["engine"], bool(r.get("shiftable")), rh, 0))
                if "deadline" in r and rh > r["deadline"]:
                    ok = False
            path = max(hd + 1 + tl for _, _, hd, tl in items)
            if path > T:
                ok = False
            for op in alt["ops"]:
                for p in op.get("preds", []):
                    if p in setup:
                        setup_consumer_tail[p].append(1 + tail[op["id"]])
            per[a] = dict(items=items, path=path, ok=ok,
                          setups=sorted({p for op in alt["ops"] for p in op.get("preds", []) if p in setup}))
        sites[sid] = dict(cohort=ckey(site.get("cohort_key")), alts=per)
    setup_items = {}
    for s, d in setup.items():
        # A y-gated setup is present only if some consumer is: tail = min over consumers.
        # An external setup is present in every solution, possibly with no consumer: tail 0
        # (lane 1 counterexample X/l1/ext_setup.json, research/ppd-l1 de36a299).
        if d.get("external_readers"):
            tl = 0
        else:
            tl = min(setup_consumer_tail[s]) if setup_consumer_tail[s] else 0
        setup_items[s] = dict(item=(d["engine"], bool(d.get("shiftable")), setup_head[s], tl),
                              external=bool(d.get("external_readers")),
                              path=setup_head[s] + 1 + tl)
    # background usage per cycle
    bg = collections.defaultdict(dict)
    for e, per in inst.get("background", {}).get("usage", {}).items():
        for c, k in per.items():
            bg[int(c)][e] = k
    free = {S: [max(0, fn(caps, bg.get(c, {}))) for c in range(T + 1)] for S, (_, fn) in SETS.items()}
    return dict(T=T, sites=sites, setup=setup_items, free=free)


def weight_in(items, S, r, q):
    w = SETS[S][0]
    return sum(w(e, sh) for e, sh, hd, tl in items if hd >= r and tl >= q)


# ------------------------------------------------------------------------------------------------
# Stage 1 model
# ------------------------------------------------------------------------------------------------
def build(inst, an, branch=None, granularity="site", max_rows=None):
    branch = branch or {}
    T = an["T"]
    m = cp_model.CpModel()
    M = m.NewIntVar(0, T, "M")
    sites = an["sites"]
    cohorts = collections.OrderedDict()
    for sid, s in sites.items():
        cohorts.setdefault(s["cohort"], []).append(sid)
    encs = sorted({a for s in sites.values() for a in s["alts"]})

    # choice variables
    x, n = {}, {}
    if granularity == "site":
        for sid, s in sites.items():
            for a, d in s["alts"].items():
                x[sid, a] = m.NewBoolVar(f"x_{sid}_{a}")
                if not d["ok"]:
                    m.Add(x[sid, a] == 0)                                   # R4
            m.AddExactlyOne(x[sid, a] for a in s["alts"])                   # R0
        for C, mem in cohorts.items():
            for a in encs:
                n[C, a] = sum(x[sid, a] for sid in mem if (sid, a) in x)
    else:
        for C, mem in cohorts.items():
            for a in encs:
                elig = [sid for sid in mem if a in sites[sid]["alts"] and sites[sid]["alts"][a]["ok"]]
                n[C, a] = m.NewIntVar(0, len(elig), f"n_{C}_{a}")           # R4 (count of eligible)
            m.Add(sum(n[C, a] for a in encs) == len(mem))                   # R0
    # branch: count boxes, fixes, setup pins
    for C, per in branch.get("counts", {}).items():
        for a, rng in per.items():
            lo, hi = (rng, rng) if isinstance(rng, int) else rng
            if (ckey(C), a) not in n:
                raise KeyError(f"branch names cohort/encoding {C}/{a} that the instance does not have")
            m.Add(n[ckey(C), a] >= lo)
            m.Add(n[ckey(C), a] <= hi)
    for sid, a in branch.get("fix", {}).items():
        if granularity == "site":
            m.Add(x[str(sid), a] == 1)
        else:
            raise ValueError("site fixes need granularity=site")

    def use(sid, a):
        """Linear expression: 'site sid picks a' (site) or None (cohort granularity)."""
        return x.get((sid, a)) if granularity == "site" else None

    # R1 setup activation
    y = {}
    for s, d in an["setup"].items():
        if d["external"]:
            y[s] = 1
            if branch.get("setup_active", {}).get(s) is False:
                m.Add(M <= -1)  # branch empty: infeasible
            continue
        y[s] = m.NewBoolVar(f"y_{s}")
        users = []
        if granularity == "site":
            users = [x[sid, a] for sid, st in sites.items() for a, ad in st["alts"].items() if s in ad["setups"]]
            for u in users:
                m.AddImplication(u, y[s])
            m.AddBoolOr(users + [y[s].Not()]) if users else m.Add(y[s] == 0)
        else:
            lits = []
            for C, mem in cohorts.items():
                for a in encs:
                    if any(s in sites[sid]["alts"].get(a, {}).get("setups", []) for sid in mem):
                        b = m.NewBoolVar(f"u_{s}_{C}_{a}")
                        m.Add(n[C, a] >= 1).OnlyEnforceIf(b)
                        m.Add(n[C, a] == 0).OnlyEnforceIf(b.Not())
                        m.AddImplication(b, y[s])
                        lits.append(b)
            m.AddBoolOr(lits + [y[s].Not()]) if lits else m.Add(y[s] == 0)
        want = branch.get("setup_active", {}).get(s)
        if want is not None:
            m.Add(y[s] == int(want))

    # R2 dependency rows
    for sid, s in sites.items():
        for a, d in s["alts"].items():
            if granularity == "site":
                m.Add(M >= d["path"]).OnlyEnforceIf(x[sid, a])
    if granularity == "cohort":
        for C, mem in cohorts.items():
            for a in encs:
                paths = [sites[sid]["alts"][a]["path"] for sid in mem if a in sites[sid]["alts"]]
                if not paths:
                    continue
                b = m.NewBoolVar(f"p_{C}_{a}")
                m.Add(n[C, a] >= 1).OnlyEnforceIf(b)
                m.Add(n[C, a] == 0).OnlyEnforceIf(b.Not())
                m.Add(M >= min(paths)).OnlyEnforceIf(b)
        # every site picks something: M >= min over its alternatives' paths
        for sid, s in sites.items():
            m.Add(M >= min(d["path"] for d in s["alts"].values() if d["ok"]) if any(
                d["ok"] for d in s["alts"].values()) else T + 1)
    for s, d in an["setup"].items():
        if d["external"]:
            m.Add(M >= d["path"])
        else:
            m.Add(M >= d["path"]).OnlyEnforceIf(y[s])

    # R3 energy rows
    heads = sorted({hd for s in sites.values() for d in s["alts"].values() for _, _, hd, _ in d["items"]}
                   | {d["item"][2] for d in an["setup"].values()})
    tails = sorted({tl for s in sites.values() for d in s["alts"].values() for _, _, _, tl in d["items"]}
                   | {d["item"][3] for d in an["setup"].values()})
    rows = 0
    for S in SETS:
        free = an["free"][S]
        pref = [0]
        for c in range(T + 1):
            pref.append(pref[-1] + free[c])
        for r in heads:
            for q in tails:
                # W as linear expression; skip rows whose W is identically 0
                terms, const = [], 0
                for sid, s in sites.items():
                    for a, d in s["alts"].items():
                        w = weight_in(d["items"], S, r, q)
                        if w == 0:
                            continue
                        if granularity == "site":
                            terms.append(w * x[sid, a])
                for s, d in an["setup"].items():
                    w = weight_in([d["item"]], S, r, q)
                    if w:
                        if d["external"]:
                            const += w
                        else:
                            terms.append(w * y[s])
                if granularity == "cohort":
                    for C, mem in cohorts.items():
                        for a in encs:
                            ws = [weight_in(sites[sid]["alts"][a]["items"], S, r, q) for sid in mem
                                  if a in sites[sid]["alts"]]
                            if ws and min(ws) > 0:
                                terms.append(min(ws) * n[C, a])
                if not terms and const == 0:
                    continue
                # F(M) = free capacity in cycles [r, M - q): table over M in [0, T]
                table = [max(0, pref[max(r, mm - q)] - pref[r]) if mm - q > r else 0 for mm in range(T + 1)]
                g = m.NewIntVar(0, max(table), f"F_{S}_{r}_{q}")
                m.AddElement(M, table, g)
                m.Add(sum(terms) + const <= g)
                rows += 1
    m.Minimize(M)
    return m, dict(M=M, x=x, n=n, y=y, energy_rows=rows)


def presolve_sizes(m):
    s = cp_model.CpSolver()
    s.parameters.num_workers = 1
    s.parameters.stop_after_presolve = True
    s.parameters.max_time_in_seconds = 30.0
    s.parameters.log_search_progress = True
    s.parameters.log_to_stdout = False
    lines = []
    s.log_callback = lines.append
    s.Solve(m)
    text = "\n".join(lines)
    out = {}
    if "Presolved" in text:
        seg = text[text.index("Presolved"):]
        mm = re.search(r"#Variables: ([\d']+)", seg)
        if mm:
            out["variables"] = int(mm.group(1).replace("'", ""))
        cons = 0
        for c in re.finditer(r"^#k(\w+): ([\d']+)", seg, re.M):
            cons += int(c.group(2).replace("'", ""))
        out["constraints"] = cons
    return out


def solve(m, h, time_limit=30.0):
    s = cp_model.CpSolver()
    s.parameters.num_workers = 1
    s.parameters.random_seed = 0
    s.parameters.max_time_in_seconds = time_limit
    t0 = time.time()
    st = s.Solve(m)
    wall = time.time() - t0
    status = s.StatusName(st)
    if st == cp_model.OPTIMAL:
        return status, s.Value(h["M"]), wall, s
    if st == cp_model.INFEASIBLE:
        return status, INF, wall, None
    return status, None, wall, s  # no certificate from FEASIBLE / UNKNOWN


def stage1_lb(inst, an, branch, granularity="site", time_limit=30.0):
    m, h = build(inst, an, branch, granularity)
    p = m.Proto()
    status, lb, wall, _ = solve(m, h, time_limit)
    return dict(status=status, lb=lb, wall=round(wall, 4),
                sizes=dict(variables=len(p.variables), constraints=len(p.constraints),
                           energy_rows=h["energy_rows"]), model=m)


def instance_sha256(path):
    import hashlib
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def certificate(name, branch_id, branch, res, theta, mode, granularity, inst_sha=None):
    lb = res["lb"]
    if lb is None:
        return None
    need = theta if mode == "strict" else theta + 1
    if lb < need:
        return None
    claim = (f"no solution in branch has objective < {theta}" if mode == "strict"
             else f"no solution in branch has objective <= {theta}")
    return {"schema": "ppd-schema/2", "id": f"cert:{name}:{branch_id}", "branch": branch_id,
            "branch_def": branch, "lb": ("inf" if lb >= INF else lb), "unit": "schedule_cycles",
            "mode": mode, "theta": theta, "claim": claim,
            "relaxation": f"l2 Stage 1 ({granularity}): R0-R4 (scripts/ppd/l2_stage1.py docstring)",
            "contains_projection": "R0-R4 hold for the projection (x, y, M) of every exact solution; proofs in "
                                   "the module docstring; scratch dropped",
            "proof": f"Stage 1 {res['status']}, value {lb} (1 worker, {res['wall']} s)",
            "solver_status": res["status"],
            "scope": {"kind": "pinned", "context": name, "instance_sha256": inst_sha,
                      "note": "background and slice boundary fixed; certifies nothing about the full kernel (T5)"}}


def priority(res, theta):
    """Order only (never prunes): lower Stage 1 bound first; slack to theta as a score in [0, 1]."""
    lb = res["lb"]
    if lb is None or lb >= INF:
        return 0.0
    return round(max(0.0, min(1.0, (theta - lb) / max(1, theta))), 4)


# ------------------------------------------------------------------------------------------------
# Branch enumeration (count vectors per cohort) and evaluation against lane 4's exact values
# ------------------------------------------------------------------------------------------------
def certify_branches(inst, branches, theta, mode="strict", granularity="cohort", time_limit=30.0,
                     inst_sha=None):
    """Programmatic entry point (for lanes 3 and 6).

    inst: instance dict (lane 4 format, X/stage2/instances/*.json).
    branches: {branch_id: {"counts": {cohort: {enc: n | [lo, hi]}}, "fix": {site: enc},
               "setup_active": {setup: bool}}} (all fields optional).
    theta: incumbent value U (schedule cycles). mode: "strict" (prune iff lb >= U) or
    "tie_preserving" (prune iff lb >= U + 1).
    Returns {branch_id: {"status": "PRUNED"|"OPEN", "lb": int|"inf"|None, "stage1_status",
             "priority", "cert": certificate|None, "wall", "workers": 1, "sizes"}}.
    lb is None when the Stage 1 solve did not finish (no bound claimed; never pruned).
    """
    an = analyse(inst)
    out = {}
    for bid, br in branches.items():
        res = stage1_lb(inst, an, br, granularity, time_limit)
        res.pop("model")
        cert = certificate(inst.get("name", "?"), bid, br, res, theta, mode, granularity, inst_sha)
        lb = res["lb"]
        out[bid] = dict(status="PRUNED" if cert else "OPEN",
                        lb=("inf" if lb is not None and lb >= INF else lb),
                        stage1_status=res["status"], priority=priority(res, theta), cert=cert,
                        closed_by="proof" if cert else None, wall=res["wall"], workers=1,
                        sizes=res["sizes"], granularity=granularity)
    return out


def obbt_counts(inst, U, granularity="site", time_limit=30.0):
    """Two-sided count intervals (OBBT): for every cohort/encoding count n[C,e] and every setup y[s],
    minimise and maximise it over Stage 1 with M <= U (tie-preserving cutoff: tied optima kept).

    Sound: every exact solution of value <= U projects into Stage 1 with M <= U, so its counts lie
    in [min, max] when both solves are OPTIMAL. A non-OPTIMAL endpoint is reported as the
    eligibility bound (no narrowing claimed).
    """
    an = analyse(inst)
    m0, h0 = build(inst, an, {}, granularity)
    p = m0.Proto()
    sizes = dict(variables=len(p.variables), constraints=len(p.constraints), energy_rows=h0["energy_rows"])
    targets = {}
    for (C, e), expr in h0["n"].items():
        targets[f"n[{C}][{e}]"] = (C, e)
    for sname, yv in h0["y"].items():
        if not isinstance(yv, int):
            targets[f"y[{sname}]"] = ("setup", sname)
    if granularity == "site":
        for (sid, e) in h0["x"]:
            targets[f"x[{sid}][{e}]"] = ("site", sid, e)
    sites = an["sites"]
    out = {}
    for name, key in targets.items():
        if key[0] == "setup":
            elig = [0, 1]
        elif key[0] == "site":
            elig = [0, 1 if sites[key[1]]["alts"][key[2]]["ok"] else 0]
        else:
            C, e = key
            mem = [sid for sid, st in sites.items() if st["cohort"] == C]
            ok = [sid for sid in mem if e in sites[sid]["alts"] and sites[sid]["alts"][e]["ok"]]
            elig = [0, len(ok)]
        res = {"eligibility": elig}
        for sense in ("min", "max"):
            m, h = build(inst, an, {}, granularity)
            m.Add(h["M"] <= U)
            var = (h["y"][key[1]] if key[0] == "setup" else
                   h["x"][key[1], key[2]] if key[0] == "site" else h["n"][key])
            m.ClearObjective()
            if sense == "min":
                m.Minimize(var)
            else:
                m.Maximize(var)
            sv = cp_model.CpSolver()
            sv.parameters.num_workers = 1
            sv.parameters.random_seed = 0
            sv.parameters.max_time_in_seconds = time_limit
            t0 = time.time()
            st = sv.Solve(m)
            wall = round(time.time() - t0, 4)
            stn = sv.StatusName(st)
            if st == cp_model.OPTIMAL:
                v = int(round(sv.ObjectiveValue()))
            elif st == cp_model.INFEASIBLE:
                v = None  # no solution of value <= U at all
            else:
                v = elig[0] if sense == "min" else elig[1]  # no claim
            res[sense] = dict(value=v, status=stn, wall=wall)
        lo, hi = res["min"]["value"], res["max"]["value"]
        res["interval"] = [lo, hi]
        res["removed"] = dict(lower=(lo is not None and lo > elig[0]), upper=(hi is not None and hi < elig[1]))
        out[name] = res
    return dict(U=U, granularity=granularity, sizes=sizes, intervals=out)


def count_vectors(inst):
    cohorts = collections.OrderedDict()
    for s in inst["sites"]:
        cohorts.setdefault(ckey(s["cohort_key"]), []).append(s)
    per = []
    for C, mem in cohorts.items():
        encs = sorted({a for s in mem for a in s["alts"]})
        vecs = [v for v in itertools.product(range(len(mem) + 1), repeat=len(encs)) if sum(v) == len(mem)]
        per.append([(C, dict(zip(encs, v))) for v in vecs])
    for combo in itertools.product(*per):
        yield {"counts": {C: v for C, v in combo}}


def key_of(counts):
    return json.dumps(counts, sort_keys=True)


L4 = Path(__file__).resolve().parent  # l4_stage2.py is vendored next to this file
L4_SHA = "unknown"


def l4():
    global L4_SHA
    sys.path.insert(0, str(L4))
    import l4_stage2  # noqa: E402
    try:
        L4_SHA = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=L4, text=True).strip()
    except Exception:  # noqa: BLE001
        pass
    return l4_stage2


def run_small(inst_path, runs_path, theta=None, granularity="site", out_dir=None, mono_time=120.0):
    inst = json.load(open(inst_path))
    an = analyse(inst)
    exact = {}
    mono = None
    if runs_path and Path(runs_path).exists():
        r = json.load(open(runs_path))
        mono = r.get("monolith")
        for e in r.get("coverage_log", []):
            if "counts" in e["branch"] and len(e["branch"]) == 1:
                exact[key_of(e["branch"]["counts"])] = (e["status"], e.get("value"))
    # theta: a VERIFIED incumbent. Re-solve the monolith with lane 4's exact model and keep its
    # value only if OPTIMAL and its schedule passes lane 4's validate().
    theta_src = "given"
    if theta is None:
        L = l4()
        t0m = time.time()
        r = L.solve(inst, {}, scratch="exact", time_limit=mono_time, workers=1)
        mono = dict(status=r["status"], value=r.get("value"), bound=r.get("bound"),
                    sizes=r.get("sizes_before_presolve"), sizes_after=r.get("sizes_after_presolve"),
                    wall=round(time.time() - t0m, 3), validation=r.get("validation"))
        ok = (r.get("validation") or {}).get("ok")
        theta = r.get("value") if r["status"] == "OPTIMAL" and ok else None
        theta_src = (f"lane 4 monolith {r['status']} value {r.get('value')}, validate() ok={ok} "
                     f"(l4_stage2 @ {L4_SHA}, scratch exact, 1 worker)")
    U = theta
    # root (whole space)
    t0 = time.time()
    root = stage1_lb(inst, an, {}, granularity)
    root_presolved = presolve_sizes(root.pop("model"))
    rows, certs = [], []
    for i, br in enumerate(count_vectors(inst)):
        res = stage1_lb(inst, an, br, granularity)
        res.pop("model")
        st_ex, val_ex = exact.get(key_of(br["counts"]), (None, None))
        exact_val = INF if st_ex == "INFEASIBLE" else val_ex
        valid = None if exact_val is None or res["lb"] is None else res["lb"] <= exact_val
        entry = dict(branch=f"B{i}", counts=br["counts"], lb=res["lb"], status=res["status"],
                     wall=res["wall"], exact_status=st_ex, exact_value=val_ex, lb_le_exact=valid,
                     priority=priority(res, U) if U else None)
        for mode in ("strict", "tie_preserving"):
            c = certificate(inst["name"], f"B{i}", br, res, U, mode, granularity,
                            instance_sha256(inst_path)) if U else None
            entry[f"pruned_{mode}"] = bool(c)
            if c:
                certs.append(c)
        rows.append(entry)
    total = time.time() - t0
    summary = dict(
        instance=inst["name"], instance_path=str(inst_path), instance_sha256=instance_sha256(inst_path),
        granularity=granularity, theta=U, theta_source=theta_src,
        root=dict(lb=root["lb"], status=root["status"], wall=root["wall"], sizes=root["sizes"],
                  sizes_after_presolve=root_presolved),
        monolith=dict(mono or {}, source="lane 4 l4_stage2.solve, scratch exact, 1 worker"),
        branches=len(rows),
        pruned_strict=sum(e["pruned_strict"] for e in rows),
        pruned_tie_preserving=sum(e["pruned_tie_preserving"] for e in rows),
        invalid=[e["branch"] for e in rows if e["lb_le_exact"] is False],
        stage1_total_wall=round(total, 3),
        exact_branches_known=sum(1 for e in rows if e["exact_status"]),
        rows=rows)
    return summary, certs


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--instances", default=str(X / "stage2" / "instances"))
    ap.add_argument("--runs", default=str(X / "stage2" / "runs"))
    ap.add_argument("--only", default=None, help="comma list of instance names")
    ap.add_argument("--granularity", default="site,cohort")
    ap.add_argument("--out", default=str(X / "stage1"))
    ap.add_argument("--extra", default="", help="comma list of extra instance paths (e.g. X/l1/ext_setup.json)")
    ap.add_argument("--stamp-only", action="store_true",
                    help="add instance_sha256 to existing outputs in --out (no solves)")
    a = ap.parse_args()
    out = Path(a.out)
    if a.stamp_only:
        for f in sorted(out.glob("*.*.json")):
            summ = json.load(open(f))
            ip = Path(summ.get("instance_path") or Path(a.instances) / f"{summ['instance']}.json")
            if not ip.exists():
                ip = Path(a.extra) if a.extra else ip
            sha = instance_sha256(ip)
            summ.update(instance_path=str(ip), instance_sha256=sha, schema="ppd-schema/2")
            json.dump(summ, open(f, "w"), indent=1)
            cf = out / "certificates" / f.name
            if cf.exists():
                cd = json.load(open(cf))
                for c in cd["certificates"]:
                    c["schema"] = "ppd-schema/2"
                    c["scope"]["instance_sha256"] = sha
                cd["schema"] = "ppd-schema/2"
                json.dump(cd, open(cf, "w"), indent=1)
            print("stamped", f.name, sha[:12])
        return
    (out / "certificates").mkdir(parents=True, exist_ok=True)
    try:
        sha = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=Path(__file__).parent,
                                      text=True).strip()
    except Exception:  # noqa: BLE001
        sha = "unknown"
    paths = ([Path(a.instances) / f"{n}.json" for n in a.only.split(",") if n] if a.only is not None
             else sorted(Path(a.instances).glob("*.json")))
    paths += [Path(x) for x in a.extra.split(",") if x]
    allsum = []
    for ip in paths:
        name = ip.stem
        for gran in a.granularity.split(","):
            summ, certs = run_small(ip, Path(a.runs) / f"{name}.json", granularity=gran)
            summ["producer"] = f"l1-macro(ppd lane 2)@{sha}"
            summ["schema"] = "ppd-schema/2"
            json.dump(summ, open(out / f"{name}.{gran}.json", "w"), indent=1)
            json.dump(dict(schema="ppd-schema/2", producer=summ["producer"], certificates=certs),
                      open(out / "certificates" / f"{name}.{gran}.json", "w"), indent=1)
            r = summ["root"]
            print(f"{name:16s} {gran:6s} theta={summ['theta']} root lb={r['lb']} ({r['status']}, {r['wall']}s) "
                  f"S1 vars/cons {r['sizes']['variables']}/{r['sizes']['constraints']} -> "
                  f"{r['sizes_after_presolve']}  mono {summ['monolith']['sizes'] and summ['monolith']['sizes'].get('variables')}/"
                  f"{summ['monolith']['sizes'] and summ['monolith']['sizes'].get('constraints')} -> {summ['monolith']['sizes_after']} | "
                  f"branches {summ['branches']} pruned strict {summ['pruned_strict']} tie {summ['pruned_tie_preserving']} "
                  f"invalid {summ['invalid']} S1 total {summ['stage1_total_wall']}s", flush=True)
            allsum.append({k: v for k, v in summ.items() if k != "rows"})
    # merge with an existing summary (runs may be split by instance / granularity)
    old = json.load(open(out / "summary.json")) if (out / "summary.json").exists() else []
    seen = {(x["instance"], x["granularity"]) for x in allsum}
    allsum = [x for x in old if (x["instance"], x["granularity"]) not in seen] + allsum
    json.dump(allsum, open(out / "summary.json", "w"), indent=1)


if __name__ == "__main__":
    sys.exit(main())
