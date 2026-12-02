"""Independent exhaustive oracle for a choice instance.

For EVERY assignment of one alternative to each site (the full product, no pruning by any bound),
solve the scheduling problem exactly and keep the assignments whose optimum equals the best.
Nothing here uses ``stage1``, ``stage2``, ``fold`` or ``bounds``. What it shares with them is the
instance format and its reading (``validate.required``), and every schedule it returns is checked
by ``validate.validate``.

The formulation differs from Stage 2: with the encoding fixed there are no encoding literals or
optional intervals; slots and precedences are time-indexed (``x[op, t]`` booleans, per-cycle linear
capacity rows); only the scratch rectangles use ``NoOverlap2D`` over (time, address), as Stage 2
does (exact address packing has no simpler exact form), so a bug in the shared rectangle rule would
be common to both. ``test_oracle_matches_study_oracle`` compares with the study oracle's stored
optima, which were computed by a different program.

Status handling: only OPTIMAL and INFEASIBLE count. Anything else raises: nothing is concluded from
a timeout.
"""

from __future__ import annotations

import collections
import itertools

from ortools.sat.python import cp_model

from .instance import VEC, check_format, leases, site_id
from .validate import required, validate


class Unproved(RuntimeError):
    pass


def assignments(inst):
    sids = [site_id(s) for s in inst["sites"]]
    alts = [list(s["alts"]) for s in inst["sites"]]
    for combo in itertools.product(*alts):
        yield dict(zip(sids, combo))


def solve_assignment(inst, enc, upper=None, time_limit=60.0, det_time=60.0):
    """Exact optimum of one fixed assignment, ``(status, makespan, schedule)``.

    ``upper``: add ``makespan <= upper`` (inclusive); INFEASIBLE then means "worse than upper"."""
    check_format(inst)
    T = inst["horizon"]
    caps = inst["resources"]
    S = inst.get("scratch_words", 1536)
    inputs = inst.get("inputs", {})
    need = required(inst, enc)
    m = cp_model.CpModel()
    bg = inst.get("background", {})
    x, cyc, sh = {}, {}, {}
    for n, spec in need.items():
        lo = spec["release"]
        if spec.get("deadline") is not None:
            hi = min(T - 1, spec["deadline"])
        else:
            hi = T - 1
        if lo > hi:
            return "INFEASIBLE", None, None
        x[n] = {t: m.NewBoolVar(f"x_{n}_{t}") for t in range(lo, hi + 1)}
        m.AddExactlyOne(x[n].values())
        cyc[n] = m.NewIntVar(lo, hi, f"c_{n}")
        m.Add(cyc[n] == sum(t * b for t, b in x[n].items()))
        if spec["shiftable"]:
            sh[n] = m.NewBoolVar(f"sh_{n}")
    # per-cycle linear capacities
    use = collections.defaultdict(list)  # (engine, t) -> [(coef, literal-or-expr)]
    bgu = collections.Counter()
    for e, per in bg.get("usage", {}).items():
        for c, k in per.items():
            bgu[e, int(c)] += k
    y = {}
    for n, spec in need.items():
        for t, b in x[n].items():
            if n in sh:
                yv = m.NewBoolVar(f"y_{n}_{t}")  # shifted AND at t
                m.AddMultiplicationEquality(yv, [b, sh[n]])
                y[n, t] = yv
                use["alu", t].append((VEC, yv))
                use[spec["engine"], t].append((1, b))
                use[spec["engine"], t].append((-1, yv))
            elif spec["engine"] in caps:
                use[spec["engine"], t].append((1, b))
    for (e, t), terms in use.items():
        m.Add(sum(c * v for c, v in terms) <= caps.get(e, 0) - bgu[e, t])
    for (e, t), k in bgu.items():
        if k > caps.get(e, 0):
            return "INFEASIBLE", None, None
    # precedences, input readiness
    reads = collections.defaultdict(list)  # value name -> reader cycle exprs
    for n, spec in need.items():
        for kind, p in spec["preds"]:
            if kind == "input":
                m.Add(cyc[n] >= inputs[p].get("ready", 0))
                reads[p].append(cyc[n])
            else:
                src = f"setup_{p}" if kind == "setup" else p
                m.Add(cyc[n] >= cyc[src] + 1)
                reads[p].append(cyc[n])
    # The assignment is fixed. For every pair of leases sharing a window, forbid all
    # schedules in which neither final read precedes every first write of its successor.
    windows = collections.defaultdict(list)
    for _, _, window, first, last in leases(inst, enc):
        owner = inst["pinned_windows"][window]
        for name in first:
            m.Add(cyc[name] >= owner["read_before"])
        m.Add(cyc[last] < owner["cover_after"])
        windows[window].append((first, last))
    for intervals in windows.values():
        for (first_x, last_x), (first_y, last_y) in itertools.combinations(intervals, 2):
            x_before = m.NewBoolVar("lease_order")
            for name in first_y:
                m.Add(cyc[last_x] <= cyc[name]).OnlyEnforceIf(x_before)
            for name in first_x:
                m.Add(cyc[last_y] <= cyc[name]).OnlyEnforceIf(x_before.Not())
    # scratch rectangles
    rx, ry = [], []
    addr = {}
    for blk in bg.get("scratch_blocks", []):
        rx.append(m.NewFixedSizeIntervalVar(blk["start"], blk["end"] - blk["start"], "bgt"))
        ry.append(m.NewFixedSizeIntervalVar(blk["addr"], blk["words"], "bga"))
    for name, d in inputs.items():
        if not reads.get(name):
            continue
        end = m.NewIntVar(0, T + 1, f"end_{name}")
        m.AddMaxEquality(end, reads[name])
        rx.append(m.NewIntervalVar(0, end, end, f"tx_{name}"))
        w = d.get("words", VEC)
        a = d.get("addr")
        if a is None:
            a = addr[name] = m.NewIntVar(0, S - w, f"a_{name}")
        ry.append(m.NewFixedSizeIntervalVar(a, w, f"ay_{name}"))
    for n, spec in need.items():
        if not spec.get("value"):
            continue
        vname = spec["setup"] if "setup" in spec else n
        end = m.NewIntVar(0, T + 1, f"end_{vname}")
        m.AddMaxEquality(end, reads.get(vname, []) + [cyc[n] + 1])
        size = m.NewIntVar(0, T + 1, f"len_{vname}")
        rx.append(m.NewIntervalVar(cyc[n], size, end, f"tx_{vname}"))
        a = addr[vname] = m.NewIntVar(0, S - spec["words"], f"a_{vname}")
        ry.append(m.NewFixedSizeIntervalVar(a, spec["words"], f"ay_{vname}"))
    if rx:
        m.AddNoOverlap2D(rx, ry)
    mk = m.NewIntVar(0, T, "makespan")
    for n in need:
        m.Add(mk >= cyc[n] + 1)
    if upper is not None:
        m.Add(mk <= upper)
    m.Minimize(mk)
    s = cp_model.CpSolver()
    s.parameters.num_workers = 1
    s.parameters.random_seed = 0
    s.parameters.max_time_in_seconds = time_limit
    s.parameters.max_deterministic_time = det_time
    st = s.Solve(m)
    name = s.StatusName(st)
    if name == "INFEASIBLE":
        return name, None, None
    if name != "OPTIMAL":
        raise Unproved(f"assignment {enc}: {name}")
    sched = dict(
        encoding=dict(enc),
        ops={
            n: dict(cycle=sum(t for t, b in x[n].items() if s.Value(b)), shifted=bool(n in sh and s.Value(sh[n])))
            for n in need
        },
        addrs={k: (v if isinstance(v, int) else s.Value(v)) for k, v in addr.items()},
    )
    return name, s.Value(mk), sched


def exhaustive(inst, time_limit=60.0, det_time=60.0, max_assignments=5000, full=True):
    """``dict(optimum, optimal, values, schedules, n_assignments)``.

    ``full`` (default): every assignment is solved to its own optimum, so ``values[key]`` is that
    value for EVERY assignment (needed to check a certificate against every assignment of value <= U,
    not only the optimal ones). ``full=False``: each solve is cut off at the best value so far
    (inclusive, so ties are kept) and ``values`` holds ``">best"`` for the worse ones; faster, and the
    optimal set is the same. Every kept schedule is validated against the instance. Solves are
    bounded by a deterministic-time budget; a solve that hits any budget raises ``Unproved``."""
    all_enc = list(assignments(inst))
    if len(all_enc) > max_assignments:
        raise ValueError(f"{len(all_enc)} assignments exceed max_assignments={max_assignments}")
    best, optimal, schedules, values = None, [], {}, {}
    for enc in all_enc:
        st, v, sched = solve_assignment(inst, enc, None if full else best, time_limit, det_time)
        key = tuple(sorted(enc.items()))
        if st == "INFEASIBLE":
            values[key] = None if full else (None if best is None else f">{best}")
            continue
        check = validate(inst, sched, v)
        if not check["ok"]:
            raise AssertionError(f"oracle schedule for {enc} invalid: {check['errors']}")
        values[key] = v
        schedules[key] = sched
        if best is None or v < best:
            best, optimal = v, []
        if v == best:
            optimal.append(enc)
    schedules = {k: v for k, v in schedules.items() if values[k] == best}
    return dict(optimum=best, optimal=optimal, values=values, schedules=schedules, n_assignments=len(all_enc))
