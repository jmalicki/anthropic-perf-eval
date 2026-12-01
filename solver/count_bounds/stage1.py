"""Stage 1: a compact relaxation of the exact choice problem (no time-indexed variables).

Ported from the PPD study (``study/joint-count-bounds`` 3e0c6b5c, ``scripts/ppd/l2_stage1.py``),
site granularity only, branch support removed. Its soundness was audited there against the exact
model and an independent oracle (``docs/research/ppd/README.md`` section 4 on that branch).

Variables: ``x[i, e]`` (site i uses encoding e), ``y[s]`` (setup s present), ``M`` (makespan).

Rows. Each holds for the projection ``(x, y, M)`` of every schedule of the exact problem
(``stage2.py``), so the relaxation contains every schedule's projection:

- R0 ``sum_e x[i, e] = 1``.
- R1 ``y[s] = OR`` of the alternatives that read s (the exact model defines setup presence as that
  OR); a setup with external readers is always present.
- R2 dependency: ``M >= P[i, e]`` when site i uses e, with ``P`` the longest latency-1 path from the
  ready times through e and its readers, + 1. Every op issues at or after its head, each successor
  one cycle later, and ``M >= last issue + 1``.
- R3 energy, for engine sets S (``arith`` = 8 x VALU + ALU slots; VALU-only for non-shiftable
  vector ops; FLOW; LOAD; STORE), every head r and tail q:
  ``W_S(r, q) <= F_S(r, M - q)``. W is the weight of the chosen ops whose head >= r and tail >= q
  (all of them issue in ``[r, M - 1 - q]``); F is the free S capacity in cycles ``[r, M - q)`` after
  the background, a constant table indexed by M (one element constraint per row). A shiftable vector
  op weighs 8 in ``arith`` whichever way it issues, and 0 in VALU-only. The single-site, q = 0 case of
  the LOAD row is the address-readiness floor of the study: loads with earliest issue >= t cannot
  finish before ``t + ceil(count / capacity)``.
- R4 ``M <= horizon``; an alternative whose path exceeds the horizon or whose reader misses its
  deadline is excluded.

Scratch is dropped (dropping constraints relaxes). ``M`` is a lower bound on the exact makespan of
every schedule whose projection it is, which is premise R2 of the count-interval theorem
(``docs/research/stage1_pareto_frontiers.md``, "Count intervals for Stage 2").
"""
from __future__ import annotations

import collections

from ortools.sat.python import cp_model

from .instance import ckey, site_id, timing

SETS = {
    "arith": (lambda e, sh: 8 if e == "valu" else (1 if e == "alu" else 0),
              lambda cap, bg: 8 * (cap["valu"] - bg.get("valu", 0)) + (cap["alu"] - bg.get("alu", 0))),
    "valu_fixed": (lambda e, sh: 1 if (e == "valu" and not sh) else 0,
                   lambda cap, bg: cap["valu"] - bg.get("valu", 0)),
    "flow": (lambda e, sh: 1 if e == "flow" else 0, lambda cap, bg: cap["flow"] - bg.get("flow", 0)),
    "load": (lambda e, sh: 1 if e == "load" else 0, lambda cap, bg: cap["load"] - bg.get("load", 0)),
    "store": (lambda e, sh: 1 if e == "store" else 0, lambda cap, bg: cap["store"] - bg.get("store", 0)),
}


def analyse(inst) -> dict:
    """Per (site, alternative): op items (engine, shiftable, head, tail), path, eligibility."""
    T = inst["horizon"]
    caps = inst["resources"]
    setup = inst.get("setup", {})
    sites = {}
    setup_consumer_tail = collections.defaultdict(list)
    tim = timing(inst)
    for site in inst["sites"]:
        sid = site_id(site)
        readers = site.get("readers", [])
        per = {}
        for a, alt in site["alts"].items():
            head, tail = tim[sid, a]
            items = [(o["engine"], bool(o.get("shiftable")), head[o["id"]], tail[o["id"]]) for o in alt["ops"]]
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
            for o in alt["ops"]:
                for p in o.get("preds", []):
                    if p in setup:
                        setup_consumer_tail[p].append(1 + tail[o["id"]])
            per[a] = dict(items=items, path=path, ok=ok,
                          setups=sorted({p for o in alt["ops"] for p in o.get("preds", []) if p in setup}))
        sites[sid] = dict(cohort=ckey(site.get("cohort_key")), alts=per)
    setup_items = {}
    for s, d in setup.items():
        # A present setup has some consumer unless it has external readers (tail 0 then: the
        # external-setup counterexample of the study's lane 1).
        if d.get("external_readers"):
            tl = 0
        else:
            tl = min(setup_consumer_tail[s]) if setup_consumer_tail[s] else 0
        hd = d.get("release", 0)
        setup_items[s] = dict(item=(d["engine"], bool(d.get("shiftable")), hd, tl),
                              external=bool(d.get("external_readers")), path=hd + 1 + tl)
    bg = collections.defaultdict(dict)
    for e, per in inst.get("background", {}).get("usage", {}).items():
        for c, k in per.items():
            bg[int(c)][e] = k
    free = {S: [max(0, fn(caps, bg.get(c, {}))) for c in range(T + 1)] for S, (_, fn) in SETS.items()}
    return dict(T=T, sites=sites, setup=setup_items, free=free)


def _weight(items, S, r, q):
    w = SETS[S][0]
    return sum(w(e, sh) for e, sh, hd, tl in items if hd >= r and tl >= q)


def build(inst, an=None):
    """Build the relaxation. Returns ``(model, handles)``; handles: M, x, y, cohorts, energy_rows."""
    an = an or analyse(inst)
    T = an["T"]
    m = cp_model.CpModel()
    M = m.NewIntVar(0, T, "M")
    sites = an["sites"]
    x = {}
    for sid, s in sites.items():
        for a, d in s["alts"].items():
            x[sid, a] = m.NewBoolVar(f"x_{sid}_{a}")
            if not d["ok"]:
                m.Add(x[sid, a] == 0)                                           # R4
        m.AddExactlyOne(x[sid, a] for a in s["alts"])                           # R0
    y = {}
    for s, d in an["setup"].items():                                            # R1
        if d["external"]:
            y[s] = 1
            continue
        y[s] = m.NewBoolVar(f"y_{s}")
        users = [x[sid, a] for sid, st in sites.items() for a, ad in st["alts"].items() if s in ad["setups"]]
        for u in users:
            m.AddImplication(u, y[s])
        if users:
            m.AddBoolOr(users + [y[s].Not()])
        else:
            m.Add(y[s] == 0)
    for sid, s in sites.items():                                                # R2
        for a, d in s["alts"].items():
            m.Add(M >= d["path"]).OnlyEnforceIf(x[sid, a])
    for s, d in an["setup"].items():
        if d["external"]:
            m.Add(M >= d["path"])
        else:
            m.Add(M >= d["path"]).OnlyEnforceIf(y[s])
    heads = sorted({hd for s in sites.values() for d in s["alts"].values() for _, _, hd, _ in d["items"]}
                   | {d["item"][2] for d in an["setup"].values()})
    tails = sorted({tl for s in sites.values() for d in s["alts"].values() for _, _, _, tl in d["items"]}
                   | {d["item"][3] for d in an["setup"].values()})
    rows = 0
    for S in SETS:                                                              # R3
        free = an["free"][S]
        pref = [0]
        for c in range(T + 1):
            pref.append(pref[-1] + free[c])
        for r in heads:
            for q in tails:
                terms, const = [], 0
                for sid, s in sites.items():
                    for a, d in s["alts"].items():
                        w = _weight(d["items"], S, r, q)
                        if w:
                            terms.append(w * x[sid, a])
                for s, d in an["setup"].items():
                    w = _weight([d["item"]], S, r, q)
                    if w:
                        if d["external"]:
                            const += w
                        else:
                            terms.append(w * y[s])
                if not terms and const == 0:
                    continue
                table = [max(0, pref[max(r, mm - q)] - pref[r]) if mm - q > r else 0 for mm in range(T + 1)]
                g = m.NewIntVar(0, max(table), f"F_{S}_{r}_{q}")
                m.AddElement(M, table, g)
                m.Add(sum(terms) + const <= g)
                rows += 1
    cohorts = collections.OrderedDict()
    for sid, s in sites.items():
        cohorts.setdefault(s["cohort"], []).append(sid)
    return m, dict(M=M, x=x, y=y, cohorts=cohorts, energy_rows=rows)
