"""Independent check of a schedule of a choice instance (no CP-SAT, nothing taken from a model).

A schedule is ``{"encoding": {site: enc}, "ops": {name: {"cycle", "shifted"}}, "addrs": {value: addr}}``
with op names ``setup_<s>``, ``<site>.<enc>.<op>`` and ``<site>.r.<reader>``, and value names
``<s>`` (setup), ``<site>.<enc>.<op>``, ``<site>.r.<reader>`` (readers with ``words``) and the
input names. Every requirement is derived from the instance:

- one encoding per site, from its alternatives; exactly the chosen alternatives' ops, every reader,
  and every setup that is external or read by a chosen op are scheduled;
- issue cycles in ``[release, horizon - 1]``; latency 1 on every edge; input ready times; reader
  deadlines;
- per-cycle slots including the background; a shifted op (only if shiftable) takes 8 ALU slots;
- scratch: every value occupies ``[w, max(last read, w + 1))`` (a live-in ``[0, last read)``, nothing
  if unread) at ``[addr, addr + words)``; rectangles, background blocks included, are disjoint and
  inside the scratch.
"""

from __future__ import annotations

import collections
import itertools

from .instance import VEC, check_format, leases, site_id, site_pred


def required(inst, encoding):
    """Ops (name -> spec) and value read edges implied by an encoding."""
    inputs, setup = inst.get("inputs", {}), inst.get("setup", {})
    ops = {}
    for site in inst["sites"]:
        sid = site_id(site)
        a = encoding[sid]
        alt = site["alts"][a]
        for o in alt["ops"]:
            preds = []
            for p in o.get("preds", []):
                if site_pred(p) is not None:
                    src = next(x for x in inst["sites"] if site_id(x) == site_pred(p))
                    preds.append(
                        ("op", f"{site_pred(p)}.{encoding[site_pred(p)]}.{src['alts'][encoding[site_pred(p)]]['out']}")
                    )
                elif p in setup:
                    preds.append(("setup", p))
                elif p in inputs:
                    preds.append(("input", p))
                else:
                    preds.append(("op", f"{sid}.{a}.{p}"))
            ops[f"{sid}.{a}.{o['id']}"] = dict(
                engine=o["engine"],
                release=o.get("release", 0),
                shiftable=bool(o.get("shiftable")),
                preds=preds,
                words=o.get("words", VEC),
                value=bool(o.get("words", VEC)),
            )
        for r in site.get("readers", []):
            ops[f"{sid}.r.{r['id']}"] = dict(
                engine=r["engine"],
                release=r.get("release", 0),
                shiftable=False,
                preds=[("op", f"{sid}.{a}.{alt['out']}")],
                deadline=r.get("deadline"),
                words=r.get("words"),
                value=bool(r.get("words")),
            )
    used = {p for spec in ops.values() for k, p in spec["preds"] if k == "setup"}
    for s, d in setup.items():
        if d.get("external_readers") or s in used:
            ops[f"setup_{s}"] = dict(
                engine=d["engine"],
                release=d.get("release", 0),
                shiftable=False,
                preds=[],
                words=d.get("words", VEC),
                value=True,
                setup=s,
            )
    return ops


def validate(inst, sched, makespan=None) -> dict:
    check_format(inst)
    errs = []
    T = inst["horizon"]
    caps = inst["resources"]
    S = inst.get("scratch_words", 1536)
    inputs = inst.get("inputs", {})
    enc = sched["encoding"]
    for site in inst["sites"]:
        if enc.get(site_id(site)) not in site["alts"]:
            errs.append(f"site {site_id(site)}: encoding {enc.get(site_id(site))!r} not an alternative")
    if errs:
        return dict(ok=False, errors=errs)
    need = required(inst, enc)
    got = sched["ops"]
    for n in sorted(set(need) ^ set(got)):
        errs.append(f"op {n}: {'missing' if n in need else 'not required'}")
    cyc = {n: got[n]["cycle"] for n in need if n in got}

    def vcycle(kind, p):
        return cyc.get(f"setup_{p}") if kind == "setup" else cyc.get(p)

    use = collections.Counter()
    for e, per in inst.get("background", {}).get("usage", {}).items():
        for c, k in per.items():
            use[e, int(c)] += k
    reads = collections.defaultdict(list)  # value name -> read cycles
    for n, spec in need.items():
        if n not in cyc:
            continue
        c = cyc[n]
        if not spec["release"] <= c <= T - 1:
            errs.append(f"{n}: cycle {c} outside [{spec['release']}, {T - 1}]")
        if spec.get("deadline") is not None and c > spec["deadline"]:
            errs.append(f"{n}: cycle {c} after deadline {spec['deadline']}")
        for kind, p in spec["preds"]:
            if kind == "input":
                if c < inputs[p].get("ready", 0):
                    errs.append(f"{n}: reads {p} before ready")
                reads[p].append(c)
            else:
                pc = vcycle(kind, p)
                if pc is None or c < pc + 1:
                    errs.append(f"{n}: reads {p} at {c}, written at {pc}")
                reads[p].append(c)
        shifted = bool(got[n].get("shifted"))
        if shifted and not spec["shiftable"]:
            errs.append(f"{n}: shifted but not shiftable")
        if shifted:
            use["alu", c] += VEC
        elif spec["engine"] in caps:  # engine "none" takes no slot
            use[spec["engine"], c] += 1
    for (e, c), k in sorted(use.items()):
        if k > caps.get(e, 0):
            errs.append(f"slots {e}@{c}: {k} > {caps.get(e, 0)}")
    windows = collections.defaultdict(list)
    for sid, a, window, first, last in leases(inst, enc):
        if last not in cyc or any(name not in cyc for name in first):
            continue  # missing ops were already reported
        start, end = min(cyc[name] for name in first), cyc[last]
        owner = inst["pinned_windows"][window]
        if start < owner["read_before"] or end >= owner["cover_after"]:
            errs.append(f"{sid}.{a}: lease {window} outside owner cycles")
        windows[window].append((start, end, f"{sid}.{a}"))
    for window, intervals in windows.items():
        for (x0, x1, x), (y0, y1, y) in itertools.combinations(intervals, 2):
            if x1 > y0 and y1 > x0:
                errs.append(f"lease {window}: overlap {x} / {y}")
    span = max(cyc.values(), default=-1) + 1
    if makespan is not None and span != makespan:
        errs.append(f"makespan {makespan} != 1 + last issue = {span}")
    # scratch rectangles (time [lo, hi), address [a, a + words))
    addrs = sched.get("addrs", {})
    rects = []
    for name, d in inputs.items():
        if reads.get(name):
            a = d.get("addr", addrs.get(name))
            rects.append((0, max(reads[name]), a, d.get("words", VEC), name))
    for n, spec in need.items():
        if not spec.get("value") or n not in cyc:
            continue
        vname = spec["setup"] if "setup" in spec else n
        w = cyc[n]
        rects.append((w, max(max(reads.get(vname, []), default=0), w + 1), addrs.get(vname), spec["words"], vname))
    for b in inst.get("background", {}).get("scratch_blocks", []):
        rects.append((b["start"], b["end"], b["addr"], b["words"], "background"))
    for lo, hi, a, words, name in rects:
        if a is None:
            errs.append(f"value {name}: no address")
        elif a < 0 or a + words > S:
            errs.append(f"value {name}: address {a}+{words} outside scratch")
    live = [r for r in rects if r[2] is not None and r[0] < r[1]]
    for i in range(len(live)):
        for j in range(i + 1, len(live)):
            p, q = live[i], live[j]
            if p[0] < q[1] and q[0] < p[1] and p[2] < q[2] + q[3] and q[2] < p[2] + p[3]:
                errs.append(f"scratch overlap {p[4]} / {q[4]}")
    return dict(ok=not errs, errors=errs[:20], makespan=span)
