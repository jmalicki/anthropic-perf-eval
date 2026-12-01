"""PPD lane 4: exact Stage 2 for one branch of one instance.

Given an INSTANCE (sites with alternative encodings, each a small DAG of ops; inputs; optional
shared setup; readers of each site's output; fixed background that is part of the instance
definition) and a BRANCH (count intervals per cohort/encoding, fixed site encodings, setup
activity), decide exactly:
  - the encoding of every site within the branch,
  - shiftable vector ops: VALU (1 slot) or 8 ALU slots in the same cycle,
  - issue cycle of every op (alternative ops, setup ops, readers),
  - slot binding (per-cycle engine capacity; unit-length ops on identical slots, so a cumulative
    within capacity always has a slot assignment: interval graph colouring),
  - scratch: every value's full footprint (8 words for vectors) at an address, as rectangles
    (address x write-slot time) with no overlap; read-before-commit: a value written in cycle w
    and last read in cycle r occupies [w, max(r, w+1)), so a word read in cycle r can be
    rewritten in cycle r.
Objective: makespan = 1 + last issue cycle of any scheduled op (background excluded).

Scratch modes: exact (NoOverlap2D, addresses), cumulative (live words <= S: a RELAXATION, valid
for lower bounds only), none (also a relaxation). Only exact results describe realisable
placements; relaxed results may only be fed back as lower bounds.

Statuses: OPTIMAL(value) / INFEASIBLE (the branch has no solution in this INSTANCE, background
included as instance data, not a pin chosen by a solver) / FEASIBLE(value, bound) / UNKNOWN.
Feedback is a conditional certificate: "no solution in <branch> of <instance> has makespan < theta"
with theta = OPTIMAL value, or the proven bound for FEASIBLE; INFEASIBLE gives theta = +inf.

Not checked here (only a realised kernel can): the instance's fidelity to the real program
(templates vs compiled ops, the background), element-wise split shifts, memory ordering across the
instance boundary, header layout and frame preservation.
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import sys
import time
from pathlib import Path

from ortools.sat.python import cp_model

VEC = 8


def ckey(k):
    if isinstance(k, dict):
        return json.dumps(k, sort_keys=True)
    if isinstance(k, str) and k.startswith("{"):
        return json.dumps(json.loads(k), sort_keys=True)
    return str(k)


def load(p):
    import hashlib
    raw = open(p, "rb").read()
    d = json.loads(raw)
    d["_sha256"] = hashlib.sha256(raw).hexdigest()
    return d


def branch_ok_static(inst, br):
    return True


def _enf(ct, lit):
    """OnlyEnforceIf for a presence literal that may be the constant True (folded choice)."""
    if lit is not True:
        ct.OnlyEnforceIf(lit)
    return ct


def solve(inst, branch, scratch="exact", time_limit=30.0, workers=1, upper=None, log=False, det_time=None,
          fold_singletons=False):
    """fold_singletons (s2_fold): a site with exactly one alternative gets presence True (no literal, no
    optional intervals). Default False keeps the original model for every branch without fix_not.
    branch["fix_not"] ({site: [encs]}) forbids those encodings. The original builder ignored fix_not and
    so solved a superset of such a leaf (its value was a lower bound on the leaf, not the leaf optimum)."""
    T = inst["horizon"]
    S = inst.get("scratch_words", 1536)
    caps = inst["resources"]
    m = cp_model.CpModel()
    sizes = {"ops": 0, "optional_intervals": 0, "encoding_literals": 0, "shift_literals": 0, "addr_vars": 0}
    bg = inst.get("background", {})
    usage = bg.get("usage", {})

    demand = {e: [] for e in caps}  # (interval, demand)
    rect_x, rect_y = [], []  # NoOverlap2D rectangles
    cum_iv, cum_d = [], []  # cumulative scratch relaxation
    ends = []

    # fixed background engine use (instance data)
    for e, per in usage.items():
        for c, k in per.items():
            demand[e].append((m.NewFixedSizeIntervalVar(int(c), 1, f"bg{e}{c}"), int(k)))
    for blk in bg.get("scratch_blocks", []):
        tx = m.NewFixedSizeIntervalVar(blk["start"], blk["end"] - blk["start"], "bgt")
        ay = m.NewFixedSizeIntervalVar(blk["addr"], blk["words"], "bga")
        rect_x.append(tx), rect_y.append(ay)
        cum_iv.append(tx), cum_d.append(blk["words"])

    # values: name -> dict(start var, present lit, words, readers list of (start var, lit))
    values = {}
    oprecs, valrecs = [], []

    def new_value(name, start, present, words, fixed_addr=None):
        values[name] = dict(start=start, present=present, words=words, readers=[], fixed_addr=fixed_addr)

    def add_op(name, engine, present, release=0, shiftable=False):
        sizes["ops"] += 1
        s = m.NewIntVar(release, T - 1, f"s_{name}")
        rec = dict(name=name, engine=engine, s=s, present=present, sh=None)
        oprecs.append(rec)
        if present is True:
            if shiftable:
                sh = m.NewBoolVar(f"sh_{name}")
                rec["sh"] = sh
                sizes["shift_literals"] += 1
                demand["valu"].append((m.NewOptionalFixedSizeIntervalVar(s, 1, sh.Not(), f"iv_{name}_v"), 1))
                demand["alu"].append((m.NewOptionalFixedSizeIntervalVar(s, 1, sh, f"iv_{name}_a"), 8))
                sizes["optional_intervals"] += 2
            else:
                demand[engine].append((m.NewFixedSizeIntervalVar(s, 1, f"iv_{name}"), 1))
            e = m.NewIntVar(1, T, f"e_{name}")
            m.Add(e == s + 1)
            ends.append((e, None))
        else:
            if shiftable:
                sh = m.NewBoolVar(f"sh_{name}")
                rec["sh"] = sh
                sizes["shift_literals"] += 1
                pv = m.NewBoolVar(f"pv_{name}")
                pa = m.NewBoolVar(f"pa_{name}")
                m.AddBoolAnd([present, sh.Not()]).OnlyEnforceIf(pv)
                m.AddBoolOr([present.Not(), sh]).OnlyEnforceIf(pv.Not())
                m.AddBoolAnd([present, sh]).OnlyEnforceIf(pa)
                m.AddBoolOr([present.Not(), sh.Not()]).OnlyEnforceIf(pa.Not())
                demand["valu"].append((m.NewOptionalFixedSizeIntervalVar(s, 1, pv, f"iv_{name}_v"), 1))
                demand["alu"].append((m.NewOptionalFixedSizeIntervalVar(s, 1, pa, f"iv_{name}_a"), 8))
                sizes["optional_intervals"] += 2
            else:
                demand[engine].append((m.NewOptionalFixedSizeIntervalVar(s, 1, present, f"iv_{name}"), 1))
                sizes["optional_intervals"] += 1
            ends.append((s, present))
        return s

    def dep(reader_start, reader_present, src_name):
        """reader issues at least one cycle after src is written; src stays live until reader."""
        v = values[src_name]
        lits = [l for l in (reader_present, v["present"]) if l is not True and l is not None]
        if v["start"] is not None:
            ct = m.Add(reader_start >= v["start"] + 1)
            if lits:
                ct.OnlyEnforceIf(lits)
        v["readers"].append((reader_start, reader_present))

    # inputs
    for name, d in inst.get("inputs", {}).items():
        new_value(name, None, True, d.get("words", VEC), fixed_addr=d.get("addr"))
        values[name]["ready"] = d.get("ready", 0)

    # setup ops (presence = OR of consumers, or forced by external readers / branch)
    setup_present = {}
    for sid, d in inst.get("setup", {}).items():
        want = branch.get("setup_active", {}).get(sid)
        if d.get("external_readers"):
            lit = True
            if want is False:
                return dict(status="INFEASIBLE", reason=f"branch deactivates setup {sid} that has external readers",
                            scope="instance", sizes=sizes)
        else:
            lit = m.NewBoolVar(f"setup_{sid}")
            if want is not None:
                m.Add(lit == int(want))
        setup_present[sid] = lit
        s = add_op(f"setup_{sid}", d["engine"], lit, release=d.get("release", 0))
        new_value(sid, s, lit, d.get("words", VEC))

    # sites
    enc = {}
    setup_users = {sid: [] for sid in setup_present}
    for site in inst["sites"]:
        sid = str(site["id"])
        allowed = list(site["alts"])
        fix = branch.get("fix", {}).get(sid)
        lits = {}
        if fold_singletons and len(allowed) == 1 and fix in (None, allowed[0]) \
                and allowed[0] not in branch.get("fix_not", {}).get(sid, []):
            lits[allowed[0]] = True
        else:
            for a in allowed:
                lit = m.NewBoolVar(f"enc_{sid}_{a}")
                sizes["encoding_literals"] += 1
                if fix is not None:
                    m.Add(lit == int(a == fix))
                if a in branch.get("fix_not", {}).get(sid, []):
                    m.Add(lit == 0)
                lits[a] = lit
            m.AddExactlyOne(lits.values())
        enc[sid] = lits
        out_start = {}
        for a, alt in site["alts"].items():
            lit = lits[a]
            for op in alt["ops"]:
                nm = f"{sid}.{a}.{op['id']}"
                s = add_op(nm, op["engine"], lit, release=op.get("release", 0), shiftable=op.get("shiftable", False))
                new_value(nm, s, lit, op.get("words", VEC))
                for p in op.get("preds", []):
                    if p in setup_present:
                        setup_users[p].append(lit)
                        dep(s, lit, p)
                    elif p in values and p in inst.get("inputs", {}):
                        _enf(m.Add(s >= values[p]["ready"]), lit)
                        values[p]["readers"].append((s, lit))
                    else:
                        dep(s, lit, f"{sid}.{a}.{p}")
            out_start[a] = f"{sid}.{a}.{alt['out']}"
        box = branch.get("interface", {}).get(f"addr_cycle:{sid}")
        if box is not None:
            for a, oname in out_start.items():
                _enf(m.Add(values[oname]["start"] >= box[0]), lits[a])
                _enf(m.Add(values[oname]["start"] <= box[1]), lits[a])
        # readers of the site output (common to all alternatives)
        for r in site.get("readers", []):
            nm = f"{sid}.r.{r['id']}"
            s = add_op(nm, r["engine"], True, release=r.get("release", 0))
            if r.get("words"):
                new_value(nm, s, True, r["words"])
            for a, oname in out_start.items():
                _enf(m.Add(s >= values[oname]["start"] + 1), lits[a])
                values[oname]["readers"].append((s, lits[a]))
            if "deadline" in r:
                m.Add(s <= r["deadline"])
    for sid, users in setup_users.items():
        lit = setup_present[sid]
        if lit is True:
            continue
        if any(u is True for u in users):  # a folded (constant) user: the setup is present
            m.Add(lit == 1)
            continue
        for u in users:
            m.AddImplication(u, lit)
        if not inst["setup"][sid].get("external_readers"):
            m.AddBoolOr(users + [lit.Not()]) if users else m.Add(lit == 0)

    # branch count constraints per cohort
    for cohort, per in branch.get("counts", {}).items():
        members = [s for s in inst["sites"] if ckey(s.get("cohort_key")) == ckey(cohort)]
        for a, rng in per.items():
            lo, hi = (rng, rng) if isinstance(rng, int) else rng
            expr = sum(enc[str(s["id"])][a] for s in members if a in enc[str(s["id"])])
            if isinstance(expr, int):  # every member folded: a constant count
                if not lo <= expr <= hi:
                    m.AddBoolOr([])  # empty clause: the branch is empty
                continue
            m.Add(expr >= lo)
            m.Add(expr <= hi)

    # engine capacities
    for e, cap in caps.items():
        if demand[e]:
            m.AddCumulative([iv for iv, _ in demand[e]], [d for _, d in demand[e]], cap)

    # scratch
    for name, v in values.items():
        rd = v["readers"]
        if not rd and v["start"] is None:
            continue  # unread live-in: dead from the start, occupies nothing
        # an unread written value still writes its words in cycle w: occupies [w, w+1)
        w0 = v["start"] if v["start"] is not None else 0
        end = m.NewIntVar(0, T + 1, f"end_{name}")
        for rs, rl in rd:
            lits = [l for l in (rl, v["present"]) if l is not True and l is not None]
            ct = m.Add(end >= rs)
            if lits:
                ct.OnlyEnforceIf(lits)
        if v["start"] is not None:
            m.Add(end >= v["start"] + 1)
        size = m.NewIntVar(0, T + 1, f"len_{name}")
        if v["present"] is True:
            tx = m.NewIntervalVar(w0, size, end, f"tx_{name}")
        else:
            tx = m.NewOptionalIntervalVar(w0, size, end, v["present"], f"tx_{name}")
            sizes["optional_intervals"] += 1
        vrec = dict(name=name, w0=w0, end=end, words=v["words"], present=v["present"], addr=None, readers=rd)
        valrecs.append(vrec)
        if scratch == "exact":
            if v.get("fixed_addr") is not None:
                vrec["addr"] = v["fixed_addr"]
                ay = m.NewFixedSizeIntervalVar(v["fixed_addr"], v["words"], f"ay_{name}")
            else:
                ad = m.NewIntVar(0, S - v["words"], f"a_{name}")
                vrec["addr"] = ad
                sizes["addr_vars"] += 1
                if v["present"] is True:
                    ay = m.NewFixedSizeIntervalVar(ad, v["words"], f"ay_{name}")
                else:
                    ay = m.NewOptionalFixedSizeIntervalVar(ad, v["words"], v["present"], f"ay_{name}")
            rect_x.append(tx), rect_y.append(ay)
        cum_iv.append(tx), cum_d.append(v["words"])
    if scratch == "exact" and rect_x:
        m.AddNoOverlap2D(rect_x, rect_y)
    elif scratch == "cumulative" and cum_iv:
        m.AddCumulative(cum_iv, cum_d, S)

    mk = m.NewIntVar(0, T, "makespan")
    for e, lit in ends:
        if lit is None:
            m.Add(mk >= e)
        else:
            m.Add(mk >= e + 1).OnlyEnforceIf(lit)
    if upper is not None:
        m.Add(mk <= upper)
    m.Minimize(mk)
    sizes["variables"] = len(m.Proto().variables)
    sizes["constraints"] = len(m.Proto().constraints)

    sol = cp_model.CpSolver()
    sol.parameters.num_workers = workers
    sol.parameters.max_time_in_seconds = time_limit
    if det_time is not None:
        sol.parameters.max_deterministic_time = det_time
    sol.parameters.random_seed = 0
    lines = []
    if True:
        sol.parameters.log_search_progress = True
        sol.parameters.log_to_stdout = False
        sol.log_callback = lines.append
    t0 = time.time()
    st = sol.Solve(m)
    wall = time.time() - t0
    text = "\n".join(lines)
    presolved = {}
    if "Presolved" in text:
        import re
        seg = text[text.index("Presolved"):]
        for k, pat in (("variables", r"#Variables: ([\d']+)"), ("intervals", r"#kInterval: ([\d']+)")):
            mm = re.search(pat, seg)
            if mm:
                presolved[k] = int(mm.group(1).replace("'", ""))
    res = dict(status=sol.StatusName(st), wall=round(wall, 3), scratch_mode=scratch, workers=workers,
               det_time_limit=det_time, deterministic_time=round(sol.ResponseProto().deterministic_time, 3),
               instance=inst.get("name"), instance_sha256=inst.get("_sha256"),
               sizes_before_presolve=sizes, sizes_after_presolve=presolved, upper=upper)
    if st in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        res["value"] = sol.Value(mk)
        res["bound"] = int(math.ceil(sol.BestObjectiveBound() - 1e-9))
        res["encoding"] = {sid: next(a for a, l in ls.items() if l is True or sol.Value(l)) for sid, ls in enc.items()}
        res["setup_active"] = {k: (True if v is True else bool(sol.Value(v))) for k, v in setup_present.items()}
        val = lambda x: x if isinstance(x, int) else (True if x is True else sol.Value(x))
        sched = [dict(name=r["name"], engine=("alu" if r["sh"] is not None and sol.Value(r["sh"]) else
                                               ("valu" if r["sh"] is not None else r["engine"])),
                      lanes=8 if (r["sh"] is not None and sol.Value(r["sh"])) else 1, cycle=sol.Value(r["s"]))
                 for r in oprecs if r["present"] is True or sol.Value(r["present"])]
        vals = []
        for r in valrecs:
            if r["present"] is True or sol.Value(r["present"]):
                vals.append(dict(name=r["name"], w=val(r["w0"]), end=sol.Value(r["end"]), words=r["words"],
                                 addr=None if r["addr"] is None else val(r["addr"]),
                                 reads=[sol.Value(rs) for rs, rl in r["readers"] if rl is True or rl is None or sol.Value(rl)]))
        res["schedule"] = dict(ops=sched, values=vals)
        res["validation"] = validate(inst, sched, vals, scratch, res["value"])
    elif st == cp_model.UNKNOWN:
        res["bound"] = int(math.ceil(sol.BestObjectiveBound() - 1e-9)) if sol.BestObjectiveBound() > 0 else None
    res["certificate"] = certificate(inst, branch, res, scratch)
    return res


def validate(inst, ops, vals, scratch, makespan):
    """Independent check of a Stage 2 solution (no CP-SAT): slots, precedence/liveness, scratch."""
    import collections
    errs = []
    caps = inst["resources"]
    use = collections.Counter()
    for e, per in inst.get("background", {}).get("usage", {}).items():
        for c, k in per.items():
            use[(e, int(c))] += k
    for o in ops:
        use[(o["engine"], o["cycle"])] += o["lanes"] if o["engine"] == "alu" else 1
    for (e, c), k in use.items():
        if k > caps[e]:
            errs.append(f"slot overflow {e}@{c}: {k}>{caps[e]}")
    if max(o["cycle"] for o in ops) + 1 != makespan:
        errs.append("makespan mismatch")
    S = inst.get("scratch_words", 1536)
    for v in vals:
        for r in v["reads"]:
            if r < v["w"] + (1 if v["name"] not in inst.get("inputs", {}) else 0):
                errs.append(f"read before write {v['name']}")
            if r > v["end"]:
                errs.append(f"read after release {v['name']}")
    if scratch == "exact":
        inputs = inst.get("inputs", {})
        rects = []
        for v in vals:
            if v["name"] in inputs:  # live-in: occupies [0, last read); unread live-ins are dead
                hi = max(v["reads"], default=0)
                if hi > 0:
                    rects.append((0, hi, v["addr"], v["addr"] + v["words"], v["name"]))
            else:  # written in cycle w: occupies [w, max(last read, w + 1))
                rects.append((v["w"], max(max(v["reads"], default=0), v["w"] + 1), v["addr"], v["addr"] + v["words"], v["name"]))
        rects += [(b["start"], b["end"], b["addr"], b["addr"] + b["words"], "bg")
                  for b in inst.get("background", {}).get("scratch_blocks", [])]
        for x in rects:
            if x[2] < 0 or x[3] > S:
                errs.append(f"address out of range {x[4]}")
        for i in range(len(rects)):
            for j in range(i + 1, len(rects)):
                a, b = rects[i], rects[j]
                if a[0] < b[1] and b[0] < a[1] and a[2] < b[3] and b[2] < a[3]:
                    errs.append(f"scratch overlap {a[4]} / {b[4]}")
    else:
        errs_note = "scratch layout not checked (relaxed mode)"
    # rule: element-wise lanes, split shifts, memory order, header layout: not modelled here
    return dict(ok=not errs, errors=errs[:10], checked=["slots incl. background", "read after write / within lifetime",
                "scratch rectangles disjoint + in range" if scratch == "exact" else "scratch: relaxed, NOT checked"])


def certificate(inst, branch, res, scratch):
    """ppd-schema/2 certificate (section 4). Unit: instance-local schedule cycles."""
    st = res["status"]
    pinned = bool(inst.get("background"))
    scope = ({"kind": "pinned", "context": "background copied from " + str(inst.get("provenance", {}).get("context", "a schedule")),
              "note": "pin-dependent: never closes a global branch (T5); feed back only as conditional"}
             if pinned else {"kind": "instance", "instance": inst["name"]})
    base = dict(id=f"cert:l4:{inst['name']}:{branch.get('id', json.dumps(branch, sort_keys=True))}",
                branch=branch.get("id", branch), unit="instance_schedule_cycles", mode="strict",
                mode_note="theta = lb: prunes against U iff lb >= U (strict, T1); tie-preserving use requires lb >= U + 1",
                instance_sha256=inst.get("_sha256"),
                relaxation=("none: exact Stage 2" if scratch == "exact" else
                            f"scratch:{scratch} (drops address layout; contains every exact solution, T2-style)"),
                solver_status=st, scope=scope)
    if st == "OPTIMAL":
        return dict(base, lb=res["value"], theta=res["value"], claim=f"no solution in branch has objective < {res['value']}",
                    proof=f"Stage 2 OPTIMAL value {res['value']} (1 worker, {res['wall']} s)",
                    exact_value=res["value"] if scratch == "exact" else None)
    if st == "INFEASIBLE":
        if res.get("upper") is not None:
            lb = res["upper"] + 1
            proof = f"Stage 2 INFEASIBLE with objective <= {res['upper']}"
        else:
            lb = inst["horizon"] + 1
            proof = f"Stage 2 INFEASIBLE within horizon {inst['horizon']} (no solution with objective <= horizon)"
        return dict(base, lb=lb, theta=lb, claim=f"no solution in branch has objective < {lb}", proof=proof)
    if st == "FEASIBLE":
        return dict(base, lb=res["bound"], theta=res["bound"], claim=f"no solution in branch has objective < {res['bound']}",
                    proof="proven best_bound of an exact model (T7); incumbent not proven optimal", incumbent=res["value"])
    return dict(base, lb=None, theta=None, claim=None, proof="UNKNOWN: timeout, no conclusion")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("instance")
    ap.add_argument("--branch", default="{}", help="JSON or path")
    ap.add_argument("--scratch", choices=["exact", "cumulative", "none"], default="exact")
    ap.add_argument("--time", type=float, default=30.0)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--upper", type=int)
    ap.add_argument("--det-time", type=float, help="CP-SAT max_deterministic_time (reproducible budget)")
    ap.add_argument("--out")
    a = ap.parse_args()
    inst = load(a.instance)
    br = json.loads(a.branch) if a.branch.strip().startswith("{") else load(a.branch)
    r = solve(inst, br, a.scratch, a.time, a.workers, a.upper, det_time=a.det_time)
    s = json.dumps(r, indent=1)
    if a.out:
        Path(a.out).write_text(s)
    print(s)
