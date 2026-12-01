"""Fold proved restrictions into the instance before Stage 2 is built.

Ported from the PPD study (``study/joint-count-bounds`` 3e0c6b5c, ``scripts/ppd/s2_fold.py``), with
count rows over site sets instead of per-cohort boxes, and without partition-log input, interface
boxes and setup pins. Only facts that exclude no solution of the restricted problem are used:

- F1 the restrictions themselves: ``fix_not`` and ``count_rows``;
- F4 count forcing per row, to a fixpoint, with ``P`` = row sites that still allow e and ``F`` = row
  sites whose domain is ``{e}``: ``|P| < lo`` or ``|F| > hi`` means no solution; ``|P| = lo`` forces e
  on P; ``|F| = hi`` removes e from ``P \\ F``;
- F6 static timing of the instance (unit latency, capacity ignored): an alternative is removed if a
  reader cannot meet its deadline or an op cannot finish inside the horizon.

Folding: removed alternatives are omitted with their ops and values; a site with one alternative left
becomes a constant (``stage2.build(..., fold_singletons=True)``); a setup no remaining alternative
reads (and without external readers) is omitted, a setup certainly read becomes always present;
unread inputs are omitted; op and reader releases are raised to their static heads (implied by the
precedences); count rows already implied by the domains are dropped. Every remaining choice,
resource, background block and scratch rule goes to the same builder unchanged.
"""

from __future__ import annotations

import copy

from .instance import site_id, timing


def propagate(inst, spec):
    T = inst["horizon"]
    sites = {site_id(s): s for s in inst["sites"]}
    dom = {sid: set(s["alts"]) for sid, s in sites.items()}
    why = []
    for sid, xs in spec.get("fix_not", {}).items():
        dom[str(sid)] -= set(xs)
    for sid, a in spec.get("fix", {}).items():
        dom[str(sid)] &= {a}
    tim = timing(inst)
    timing_out = {}
    for sid, s in sites.items():
        for a in sorted(dom[sid]):
            alt = s["alts"][a]
            head, tail = tim[sid, a]
            ho = head[alt["out"]]
            timing_out[sid, a] = (head, ho)
            bad = None
            for r in s.get("readers", []):
                if "deadline" in r and max(r.get("release", 0), ho + 1) > r["deadline"]:
                    bad = f"reader {r['id']} deadline {r['deadline']}"
            if any(head[o] + tail[o] > T - 1 for o in head) or (s.get("readers") and ho + 1 > T - 1):
                bad = "horizon"
            if bad:
                dom[sid].discard(a)
                why.append(f"F6 {sid}.{a}: {bad}")
    rows = spec.get("count_rows", [])
    changed = True
    while changed:
        changed = False
        for row in rows:
            x, lo, hi = row["enc"], row["lo"], row["hi"]
            P = [str(s) for s in row["sites"] if x in dom[str(s)]]
            F = [s for s in P if dom[s] == {x}]
            if len(P) < lo or len(F) > hi:
                return None, why + [f"F4 {x} over {row['sites']}: |P|={len(P)} < lo={lo} or |F|={len(F)} > hi={hi}"]
            if len(P) == lo:
                for s in P:
                    if dom[s] != {x}:
                        dom[s] = {x}
                        changed = True
                        why.append(f"F4 {s} forced to {x}")
            if len(F) == hi:
                for s in P:
                    if s not in F:
                        dom[s].discard(x)
                        changed = True
                        why.append(f"F4 {s} loses {x}")
        if any(not d for d in dom.values()):
            return None, why + ["empty domain " + ",".join(s for s, d in dom.items() if not d)]
    return dict(dom=dom, timing=timing_out), why


def fold(inst, spec):
    """Return the reduced model and restrictions, or two Nones if proved empty.

    Retained sites and alternatives keep their IDs for original-instance validation and
    materialization. The source instance carries the original incumbent and baseline.
    """
    pr, why = propagate(inst, spec)
    rep = dict(facts=why)
    if pr is None:
        rep["empty"] = True
        return None, None, rep
    dom, timing = pr["dom"], pr["timing"]
    fi = copy.deepcopy({k: v for k, v in inst.items() if k not in ("_sha256", "_source_schedule")})
    fi["name"] = inst.get("name", "?") + ".folded"
    for s in fi["sites"]:
        sid = site_id(s)
        s["alts"] = {a: alt for a, alt in s["alts"].items() if a in dom[sid]}
        if "eligible" in s:
            s["eligible"] = [a for a in s["eligible"] if a in dom[sid]]
        if "baseline" in s and s["baseline"] not in dom[sid]:
            del s["baseline"]
        for a, alt in s["alts"].items():
            head, _ = timing[sid, a]
            for o in alt["ops"]:
                o["release"] = max(o.get("release", 0), head[o["id"]])
        hmin = min(timing[sid, a][1] for a in s["alts"]) + 1
        for r in s.get("readers", []):
            r["release"] = max(r.get("release", 0), hmin)
    users = {
        st: [
            (site_id(s), a)
            for s in fi["sites"]
            for a, alt in s["alts"].items()
            if any(st in o.get("preds", []) for o in alt["ops"])
        ]
        for st in fi.get("setup", {})
    }
    setups = {}
    for st, d in fi.get("setup", {}).items():
        rem = users[st]
        if not rem and not d.get("external_readers"):
            continue
        d = dict(d)
        if any(dom[sid] == {a} for sid, a in rem):
            d["external_readers"] = True
        setups[st] = d
    fi["setup"] = setups
    read = {p for s in fi["sites"] for alt in s["alts"].values() for o in alt["ops"] for p in o.get("preds", [])}
    fi["inputs"] = {k: v for k, v in fi.get("inputs", {}).items() if k in read}
    rows = []
    for row in spec.get("count_rows", []):
        P = [str(s) for s in row["sites"] if row["enc"] in dom[str(s)]]
        F = [s for s in P if dom[s] == {row["enc"]}]
        if row["lo"] <= len(F) and len(P) <= row["hi"]:
            continue  # implied by the domains
        rows.append(dict(row, sites=[str(s) for s in row["sites"]]))
    fb = {"count_rows": rows} if rows else {}
    rep.update(
        alts_before=sum(len(s["alts"]) for s in inst["sites"]),
        alts_after=sum(len(s["alts"]) for s in fi["sites"]),
        folded_sites=sum(1 for s in fi["sites"] if len(s["alts"]) == 1),
        count_rows_kept=len(rows),
        domains={sid: sorted(d) for sid, d in dom.items()},
    )
    return fi, fb, rep
