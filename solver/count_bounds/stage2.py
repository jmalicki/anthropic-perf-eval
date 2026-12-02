"""Stage 2: the exact choice problem as a CP-SAT model (encodings, issue cycles, shifts, addresses).

Ported from the PPD study (``study/joint-count-bounds`` 3e0c6b5c, ``scripts/ppd/l4_stage2.py``,
exact scratch mode only). Changes: count restrictions are rows over arbitrary site sets
(``count_rows``), so cohort and joint counts share one form; interface boxes and setup pins are
dropped; schedules are returned in the form ``validate.py`` checks independently.

Decides the encoding of every site, the issue cycle of every op, VALU or 8 ALU slots for shiftable
ops, and a scratch address for every value. Scratch is exact: values are rectangles
(address x time) under NoOverlap2D, a value written in cycle w and last read in r occupying
``[w, max(r, w + 1))``. Objective: makespan = 1 + last issue cycle.

Branch (all optional): ``fix`` ``{site: enc}``, ``fix_not`` ``{site: [enc]}``, ``count_rows``
``[{"sites": [...], "enc": e, "lo": int, "hi": int}]``.
"""

from __future__ import annotations

import collections
import itertools
import time

from ortools.sat.python import cp_model

from .energy_projection import issue_modes
from .instance import VEC, check_format, leases, site_id, site_order, site_pred
from .validate import validate


def _enf(ct, lit):
    if lit is not True:
        ct.OnlyEnforceIf(lit)
    return ct


class Built:
    """A built Stage 2 model with the handles needed to read and extend it."""

    def __init__(self, model, mk, enc, oprecs, valrecs, sizes):
        self.model, self.mk, self.enc, self.oprecs, self.valrecs, self.sizes = model, mk, enc, oprecs, valrecs, sizes


def build(inst, branch=None, upper=None, fold_singletons=False) -> Built:
    """``fold_singletons``: a site with one alternative left gets presence True (no literal, no
    optional intervals). ``upper``: ``makespan <= upper`` (inclusive)."""
    check_format(inst)
    branch = branch or {}
    T = inst["horizon"]
    S = inst.get("scratch_words", 1536)
    caps = inst["resources"]
    m = cp_model.CpModel()
    sizes = {"ops": 0, "optional_intervals": 0, "encoding_literals": 0, "shift_literals": 0}
    bg = inst.get("background", {})
    demand = {e: [] for e in caps}
    rect_x, rect_y = [], []
    ends = []
    for e, per in bg.get("usage", {}).items():
        for c, k in per.items():
            demand[e].append((m.NewFixedSizeIntervalVar(int(c), 1, f"bg{e}{c}"), int(k)))
    for blk in bg.get("scratch_blocks", []):
        rect_x.append(m.NewFixedSizeIntervalVar(blk["start"], blk["end"] - blk["start"], "bgt"))
        rect_y.append(m.NewFixedSizeIntervalVar(blk["addr"], blk["words"], "bga"))
    values, oprecs, valrecs = {}, [], []

    def new_value(name, start, present, words, fixed_addr=None):
        values[name] = dict(start=start, present=present, words=words, readers=[], fixed_addr=fixed_addr)

    def add_op(name, engine, present, release=0, shiftable=False):
        sizes["ops"] += 1
        s = m.NewIntVar(release, T - 1, f"s_{name}")
        rec = dict(name=name, engine=engine, s=s, present=present, sh=None)
        oprecs.append(rec)
        modes = issue_modes(engine, shiftable)
        if shiftable:
            sh = m.NewBoolVar(f"sh_{name}")
            rec["sh"] = sh
            sizes["shift_literals"] += 1
            if present is True:
                pv, pa = sh.Not(), sh
            else:
                pv, pa = m.NewBoolVar(f"pv_{name}"), m.NewBoolVar(f"pa_{name}")
                m.AddBoolAnd([present, sh.Not()]).OnlyEnforceIf(pv)
                m.AddBoolOr([present.Not(), sh]).OnlyEnforceIf(pv.Not())
                m.AddBoolAnd([present, sh]).OnlyEnforceIf(pa)
                m.AddBoolOr([present.Not(), sh.Not()]).OnlyEnforceIf(pa.Not())
            for (physical, slots), lit in zip(modes, (pv, pa), strict=True):
                interval = m.NewOptionalFixedSizeIntervalVar(s, 1, lit, f"iv_{name}_{physical}")
                demand[physical].append((interval, slots))
            sizes["optional_intervals"] += 2
        elif modes and engine in caps:
            ((physical, slots),) = modes
            if present is True:
                interval = m.NewFixedSizeIntervalVar(s, 1, f"iv_{name}")
            else:
                interval = m.NewOptionalFixedSizeIntervalVar(s, 1, present, f"iv_{name}")
                sizes["optional_intervals"] += 1
            demand[physical].append((interval, slots))
        ends.append((s, present))
        return s

    def dep(reader_start, reader_present, src):
        v = values[src]
        lits = [lit for lit in (reader_present, v["present"]) if lit is not True]
        if v["start"] is not None:
            ct = m.Add(reader_start >= v["start"] + 1)
            if lits:
                ct.OnlyEnforceIf(lits)
        v["readers"].append((reader_start, reader_present))

    for name, d in inst.get("inputs", {}).items():
        new_value(name, None, True, d.get("words", VEC), fixed_addr=d.get("addr"))
        values[name]["ready"] = d.get("ready", 0)
    setup_present = {}
    for s, d in inst.get("setup", {}).items():
        lit = True if d.get("external_readers") else m.NewBoolVar(f"setup_{s}")
        setup_present[s] = lit
        st = add_op(f"setup_{s}", d["engine"], lit, release=d.get("release", 0))
        new_value(s, st, lit, d.get("words", VEC))
    enc = {}
    setup_users = {s: [] for s in setup_present}
    fix_not = {str(k): set(v) for k, v in branch.get("fix_not", {}).items()}
    fix = {str(k): v for k, v in branch.get("fix", {}).items()}
    by_id = {site_id(st): st for st in inst["sites"]}
    pending = []  # (op start, literal, site id, alternative, preds): edges added once all values exist
    for sid in site_order(inst):
        site = by_id[sid]
        allowed = list(site["alts"])
        lits = {}
        if (
            fold_singletons
            and len(allowed) == 1
            and fix.get(sid) in (None, allowed[0])
            and allowed[0] not in fix_not.get(sid, ())
        ):
            lits[allowed[0]] = True
        else:
            for a in allowed:
                lit = m.NewBoolVar(f"enc_{sid}_{a}")
                sizes["encoding_literals"] += 1
                if sid in fix:
                    m.Add(lit == int(a == fix[sid]))
                if a in fix_not.get(sid, ()):
                    m.Add(lit == 0)
                lits[a] = lit
            m.AddExactlyOne(lits.values())
        enc[sid] = lits
        for a, alt in site["alts"].items():
            lit = lits[a]
            for o in alt["ops"]:
                nm = f"{sid}.{a}.{o['id']}"
                st = add_op(nm, o["engine"], lit, release=o.get("release", 0), shiftable=o.get("shiftable", False))
                new_value(nm, st, lit, o.get("words", VEC))
                pending.append((st, lit, sid, a, o.get("preds", [])))
    out_of = {sid: {a: f"{sid}.{a}.{alt['out']}" for a, alt in by_id[sid]["alts"].items()} for sid in by_id}
    for st, lit, sid, a, preds in pending:
        for p in preds:
            src = site_pred(p)
            if src is not None:
                for b, oname in out_of[src].items():
                    lits = [x for x in (lit, enc[src][b]) if x is not True]
                    ct = m.Add(st >= values[oname]["start"] + 1)
                    if lits:
                        ct.OnlyEnforceIf(lits)
                    values[oname]["readers"].append((st, lit))  # the scratch rows AND in the value's presence
            elif p in setup_present:
                setup_users[p].append(lit)
                dep(st, lit, p)
            elif p in inst.get("inputs", {}):
                _enf(m.Add(st >= values[p]["ready"]), lit)
                values[p]["readers"].append((st, lit))
            else:
                dep(st, lit, f"{sid}.{a}.{p}")
    for sid in site_order(inst):
        site, lits, out = by_id[sid], enc[sid], out_of[sid]
        for r in site.get("readers", []):
            nm = f"{sid}.r.{r['id']}"
            st = add_op(nm, r["engine"], True, release=r.get("release", 0))
            if r.get("words"):
                new_value(nm, st, True, r["words"])
            for a, oname in out.items():
                _enf(m.Add(st >= values[oname]["start"] + 1), lits[a])
                values[oname]["readers"].append((st, lits[a]))
            if "deadline" in r:
                m.Add(st <= r["deadline"])
    for s, users in setup_users.items():
        lit = setup_present[s]
        if lit is True:
            continue
        if any(u is True for u in users):
            m.Add(lit == 1)
            continue
        for u in users:
            m.AddImplication(u, lit)
        if users:
            m.AddBoolOr(users + [lit.Not()])
        else:
            m.Add(lit == 0)
    windows = collections.defaultdict(list)
    for sid, a, window, first, last in leases(inst):
        lit = enc[sid][a]
        owner = inst["pinned_windows"][window]
        start = m.NewIntVar(0, T - 1, f"lease_start_{sid}_{a}")
        end = values[last]["start"]
        m.AddMinEquality(start, [values[name]["start"] for name in first])
        _enf(m.Add(start >= owner["read_before"]), lit)  # reads precede commits within a bundle
        _enf(m.Add(end < owner["cover_after"]), lit)
        windows[window].append((start, end, lit))
    for intervals in windows.values():
        for (x0, x1, px), (y0, y1, py) in itertools.combinations(intervals, 2):
            active = [p for p in (px, py) if p is not True]
            x_before = m.NewBoolVar("lease_order")
            m.Add(x1 <= y0).OnlyEnforceIf(active + [x_before])
            m.Add(y1 <= x0).OnlyEnforceIf(active + [x_before.Not()])
    for row in branch.get("count_rows", []):
        terms = [enc[str(s)][row["enc"]] for s in row["sites"] if row["enc"] in enc[str(s)]]
        const = sum(1 for t in terms if t is True)
        lits = [t for t in terms if t is not True]
        lo, hi = row["lo"] - const, row["hi"] - const
        if lo > len(lits) or hi < 0:
            m.AddBoolOr([])  # the row cannot hold: no solution
            continue
        if lits:
            if lo > 0:
                m.Add(sum(lits) >= lo)
            if hi < len(lits):
                m.Add(sum(lits) <= hi)
    for e, cap in caps.items():
        if demand[e]:
            m.AddCumulative([iv for iv, _ in demand[e]], [d for _, d in demand[e]], cap)
    for name, v in values.items():
        # A store can anchor memory precedence without defining a scratch value.
        if v["words"] == 0 and name not in setup_present and name not in inst.get("inputs", {}):
            continue
        rd = v["readers"]
        if not rd and v["start"] is None:
            continue
        w0 = v["start"] if v["start"] is not None else 0
        end = m.NewIntVar(0, T + 1, f"end_{name}")
        for rs, rl in rd:
            lits = [lit for lit in (rl, v["present"]) if lit is not True]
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
        if v["fixed_addr"] is not None:
            ad = v["fixed_addr"]
            ay = m.NewFixedSizeIntervalVar(ad, v["words"], f"ay_{name}")
        else:
            ad = m.NewIntVar(0, S - v["words"], f"a_{name}")
            if v["present"] is True:
                ay = m.NewFixedSizeIntervalVar(ad, v["words"], f"ay_{name}")
            else:
                ay = m.NewOptionalFixedSizeIntervalVar(ad, v["words"], v["present"], f"ay_{name}")
        rect_x.append(tx)
        rect_y.append(ay)
        valrecs.append(dict(name=name, present=v["present"], addr=ad))
    if rect_x:
        m.AddNoOverlap2D(rect_x, rect_y)
    mk = m.NewIntVar(0, T, "makespan")
    for st, lit in ends:
        _enf(m.Add(mk >= st + 1), lit)
    if upper is not None:
        m.Add(mk <= upper)
    m.Minimize(mk)
    sizes["variables"] = len(m.Proto().variables)
    sizes["constraints"] = len(m.Proto().constraints)
    return Built(m, mk, enc, oprecs, valrecs, sizes)


def _on(sol, lit):
    return lit is True or bool(sol.Value(lit))


def add_choice_hints(built: Built, hints) -> dict:
    """Add source-validated encoding proposals where the built model has a literal.

    Hints for eliminated alternatives and singleton constants need no CP-SAT entry.
    Return the proposals added to the solver using their original site and encoding IDs.
    """
    applied = {}
    for site, alt in hints.items():
        sid = str(site)
        lit = built.enc.get(sid, {}).get(alt)
        if lit is not None and lit is not True:
            built.model.AddHint(lit, 1)
            applied[sid] = alt
    return applied


def extract(b: Built, sol) -> dict:
    """The solver's schedule in the neutral form of ``validate.py``."""
    encoding = {sid: next(a for a, lit in ls.items() if _on(sol, lit)) for sid, ls in b.enc.items()}
    ops = {
        r["name"]: dict(cycle=sol.Value(r["s"]), shifted=bool(r["sh"] is not None and sol.Value(r["sh"])))
        for r in b.oprecs
        if _on(sol, r["present"])
    }
    addrs = {
        r["name"]: (r["addr"] if isinstance(r["addr"], int) else sol.Value(r["addr"]))
        for r in b.valrecs
        if _on(sol, r["present"])
    }
    return dict(encoding=encoding, ops=ops, addrs=addrs)


def run(b: Built, inst, time_limit=30.0, det_time=None, workers=1, first_solution=False) -> dict:
    """Solve a built model. Every returned schedule is checked by ``validate.validate`` against
    ``inst`` (pass the ORIGINAL instance when ``b`` was built from a folded one)."""
    sol = cp_model.CpSolver()
    sol.parameters.num_workers = workers
    sol.parameters.max_time_in_seconds = time_limit
    sol.parameters.random_seed = 0
    if det_time is not None:
        sol.parameters.max_deterministic_time = det_time
    if first_solution:
        sol.parameters.stop_after_first_solution = True
    t0 = time.time()
    st = sol.Solve(b.model)
    res = dict(status=sol.StatusName(st), wall=round(time.time() - t0, 3), sizes=dict(b.sizes))
    if st in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        res["value"] = sol.Value(b.mk)
        res["schedule"] = extract(b, sol)
        res["validation"] = validate(inst, res["schedule"], res["value"])
    return res


def solve(inst, branch=None, upper=None, fold_singletons=False, check_inst=None, **kw) -> dict:
    return run(build(inst, branch, upper, fold_singletons), check_inst or inst, **kw)


def optimal_choice_set(inst, branch=None, fold_singletons=False, check_inst=None, time_limit=30.0, det_time=None):
    """Optimum and the SET of encoding vectors that reach it, by exhaustive no-good enumeration.

    Solve to optimality; then, with ``makespan <= optimum``, repeatedly find a schedule, check it
    with ``validate`` (against ``check_inst``, the original instance), and forbid its encoding vector,
    until INFEASIBLE. Any other status raises: nothing is concluded from a timeout.
    """
    check_inst = check_inst or inst
    first = solve(inst, branch, None, fold_singletons, check_inst, time_limit=time_limit, det_time=det_time)
    if first["status"] != "OPTIMAL":
        raise RuntimeError(f"no proved optimum: {first['status']}")
    if not first["validation"]["ok"]:
        raise RuntimeError(f"invalid schedule: {first['validation']['errors']}")
    opt = first["value"]
    b = build(inst, branch, opt, fold_singletons)
    found = []
    while True:
        r = run(b, check_inst, time_limit=time_limit, det_time=det_time)
        if r["status"] == "INFEASIBLE":
            break
        if r["status"] not in ("OPTIMAL", "FEASIBLE"):
            raise RuntimeError(f"enumeration stopped on {r['status']}")
        if not r["validation"]["ok"]:
            raise RuntimeError(f"invalid schedule: {r['validation']['errors']}")
        vec = r["schedule"]["encoding"]
        found.append(vec)
        # no-good on the free literals of this vector
        nog = [b.enc[sid][a].Not() for sid, a in vec.items() if b.enc[sid][a] is not True]
        if not nog:
            break  # every site folded: the only vector
        b.model.AddBoolOr(nog)
    return opt, found, first["sizes"]
