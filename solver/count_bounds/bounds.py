"""Certified count bounds at a feasible cutoff, and the Stage 2 restrictions they justify.

Pipeline (``derive``):

1. U: the makespan of a validated feasible schedule of the instance (``upper.py``). No U, no bound.
2. Endpoints: over the Stage 1 relaxation (``stage1.py``) with ``M <= U`` (inclusive, so tied
   optima stay), minimise and maximise every site literal ``x[i, e]``, every cohort count
   ``sum_{i in C} x[i, e]`` and every joint count ``sum_i x[i, e]``. One CP-SAT solve per endpoint.
3. Restrictions, only from endpoints whose solve is OPTIMAL:
   - ``max x[i, e] = 0``: e is excluded at site i (``fix_not``);
   - ``min x[i, e] = 1``: site i is forced to e (every other alternative excluded);
   - a proved count endpoint tighter than what the site domains already imply: a count row.
   FEASIBLE, UNKNOWN, an exception or any other status imposes nothing (fail open). INFEASIBLE
   contradicts the validated U (its schedule projects into the relaxation): it would mean the
   relaxation is unsound, so the certificate records a ``contradiction``, a warning is printed and
   NOTHING is restricted.

Soundness (count-interval theorem, ``docs/research/stage1_pareto_frontiers.md``): every schedule of
cost ``<= U`` projects into the relaxation with ``M <= U``, so it satisfies every proved endpoint.
Adding the rows to Stage 2 removes no schedule of cost ``<= U``, ties included; in particular every
optimal schedule, and so every optimal encoding vector, survives.

Scope: the claims hold for the instance named by its sha256, at cutoff U, against the Stage 1
relaxation and Stage 2 model in this package. They are not bounds on any kernel.
"""

from __future__ import annotations

import sys
import time

from ortools.sat.python import cp_model

from . import stage1
from .instance import check_format, site_id
from .upper import upper_bound
from .validate import validate


def cpsat_endpoint(model, expr, sense, time_limit, det_time):
    """Default endpoint solver: ``(status name, value or None)``."""
    if sense == "min":
        model.Minimize(expr)
    else:
        model.Maximize(expr)
    sol = cp_model.CpSolver()
    sol.parameters.num_workers = 1
    sol.parameters.random_seed = 0
    sol.parameters.max_time_in_seconds = time_limit
    if det_time is not None:
        sol.parameters.max_deterministic_time = det_time
    st = sol.Solve(model)
    value = int(round(sol.ObjectiveValue())) if st in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None
    return sol.StatusName(st), value


def targets(inst, handles):
    """``name -> (kind, site list, encoding)`` for every literal, cohort count and joint count."""
    out = {}
    x = handles["x"]
    multi = {sid for (sid, _) in x if sum(1 for (s, _) in x if s == sid) > 1}  # single-alternative sites
    x = {k: v for k, v in x.items() if k[0] in multi}  # have nothing to bound
    for sid, a in x:
        out[f"x[{sid}][{a}]"] = ("site", [sid], a)
    encs = sorted({a for (_, a) in x})
    for C, mem in handles["cohorts"].items():
        for a in encs:
            sites = [s for s in mem if (s, a) in x]
            if len(sites) > 1:
                out[f"n[{C}][{a}]"] = ("cohort", sites, a)
    if sum(1 for mem in handles["cohorts"].values() if any(s in multi for s in mem)) > 1:
        for a in encs:
            sites = [s for (s, b) in x if b == a]
            if len(sites) > 1:
                out[f"n[*][{a}]"] = ("joint", sites, a)
    return out


def endpoints_at(inst, U, time_limit=10.0, det_time=5.0, endpoint=cpsat_endpoint):
    """Min and max of every target over Stage 1 with ``M <= U``. Each record keeps its status;
    ``proved`` is the value only when the status is OPTIMAL, else None."""
    an = stage1.analyse(inst)
    m0, h0 = stage1.build(inst, an)
    sizes = dict(
        variables=len(m0.Proto().variables), constraints=len(m0.Proto().constraints), energy_rows=h0["energy_rows"]
    )
    recs = {}
    for name, (kind, sites, a) in targets(inst, h0).items():
        rec = dict(kind=kind, sites=sites, enc=a, eligible=[0, len(sites)])
        for sense in ("min", "max"):
            m, h = stage1.build(inst, an)
            m.Add(h["M"] <= U)
            expr = sum(h["x"][s, a] for s in sites)
            try:
                status, value = endpoint(m, expr, sense, time_limit, det_time)
            except Exception as exc:  # noqa: BLE001 - any failure proves nothing
                status, value = f"ERROR: {exc!r}", None
            rec[sense] = dict(status=status, value=value, proved=value if status == "OPTIMAL" else None)
        recs[name] = rec
    return recs, sizes


def restrictions_from(inst, recs):
    """Stage 2 restrictions justified by proved endpoints only (missing evidence: no restriction)."""
    sites = {site_id(s): s for s in inst["sites"]}
    dom = {sid: set(s["alts"]) for sid, s in sites.items()}
    for rec in recs.values():
        if rec["kind"] != "site":
            continue
        sid, a = rec["sites"][0], rec["enc"]
        if rec["max"]["proved"] == 0:
            dom[sid].discard(a)
        if rec["min"]["proved"] == 1:
            dom[sid] &= {a}
    fix_not = {sid: sorted(set(sites[sid]["alts"]) - d) for sid, d in dom.items() if d != set(sites[sid]["alts"])}
    rows = []
    for name, rec in recs.items():
        if rec["kind"] == "site":
            continue
        a = rec["enc"]
        lo, hi = rec["min"]["proved"], rec["max"]["proved"]
        forced = sum(1 for s in rec["sites"] if dom[s] == {a})
        possible = sum(1 for s in rec["sites"] if a in dom[s])
        lo = lo if lo is not None and lo > forced else None
        hi = hi if hi is not None and hi < possible else None
        if lo is None and hi is None:
            continue
        rows.append(
            dict(
                name=name,
                sites=list(rec["sites"]),
                enc=a,
                lo=forced if lo is None else lo,
                hi=possible if hi is None else hi,
            )
        )
    # with two encodings left at every site of a row, the row on one encoding implies the other's:
    # both are OBBT endpoints at the same U over the same sites, so the kept interval is exactly the
    # complement (|sites| - k) of the dropped one; dropping a row only relaxes in any case
    kept = []
    for row in rows:
        twin = next((r for r in kept if r["sites"] == row["sites"] and r["enc"] != row["enc"]), None)
        if twin and all(dom[s] == {row["enc"], twin["enc"]} for s in row["sites"]):
            continue
        kept.append(row)
    rows = kept
    spec = {}
    if fix_not:
        spec["fix_not"] = fix_not
    if rows:
        spec["count_rows"] = rows
    return spec


def derive(
    inst,
    upper="greedy",
    time_limit=10.0,
    det_time=5.0,
    endpoint=cpsat_endpoint,
    schedule=None,
    schedule_source="given schedule",
    setup_source=None,
) -> dict:
    """The full certificate: U and its source, every endpoint with its status, the restrictions.

    U is computed from the instance (``upper``), or is the makespan of ``schedule`` (for example the
    source placement of a window), which is validated here first: an invalid schedule gives no U."""
    t0 = time.time()
    check_format(inst)
    if schedule is not None and setup_source is not None:
        raise ValueError("give either a target schedule or a compatible setup source")
    if schedule is None:
        ub = upper_bound(inst, upper, time_limit=time_limit, det_time=det_time, setup_source=setup_source)
        U, source, schedule = ub["U"], ub["source"], ub["schedule"]
    else:
        span = max(o["cycle"] for o in schedule["ops"].values()) + 1
        v = validate(inst, schedule, span)
        U, source = (
            (span, f"{schedule_source}, validated")
            if v["ok"]
            else (None, f"{schedule_source} invalid: {v['errors'][:3]}")
        )
    cert = dict(
        instance=inst.get("name"),
        instance_sha256=inst.get("_sha256"),
        U=U,
        U_source=source,
        cutoff=None if U is None else f"makespan <= {U} (inclusive: tied optima kept)",
        relaxation="count_bounds.stage1 (site granularity, rows R0-R4, scratch dropped)",
        scope=(inst.get("provenance") or {}).get("scope")
        or "SCOPED: this instance (sha256 above) at this cutoff; not a bound on any kernel",
    )
    if inst.get("pinned_windows"):
        cert["scope"] = inst["scope"]
        cert["relaxation"] += "; temporary-memory leases dropped"
    if U is None:
        cert.update(
            endpoints={},
            restrictions={},
            stage1_sizes=None,
            note="no validated feasible schedule: nothing proved, nothing restricted",
        )
    else:
        recs, sizes = endpoints_at(inst, U, time_limit, det_time, endpoint)
        bad = sorted(f"{n}.{s}" for n, r in recs.items() for s in ("min", "max") if r[s]["status"] == "INFEASIBLE")
        if bad:
            cert["contradiction"] = (
                f"Stage 1 INFEASIBLE at M <= {U} ({', '.join(bad[:5])}) although a validated "
                f"schedule has cost {U}: relaxation unsound or scope mismatch; nothing restricted"
            )
            print(f"WARNING: {inst.get('name')}: {cert['contradiction']}", file=sys.stderr)
        restr = {} if bad else restrictions_from(inst, recs)
        cert.update(endpoints=recs, stage1_sizes=sizes, restrictions=restr)
        # self-check: the schedule that supplied U has cost U, so it must satisfy everything proved
        miss = violations(cert, schedule["encoding"])
        if miss and not bad:
            cert["contradiction"] = (
                f"the schedule that supplied U={U} violates proved bounds {miss[:5]}: "
                "relaxation unsound or models disagree; nothing restricted"
            )
            print(f"WARNING: {inst.get('name')}: {cert['contradiction']}", file=sys.stderr)
            cert["restrictions"] = {}
        cert["unproved"] = sorted(f"{n}.{s}" for n, r in recs.items() for s in ("min", "max") if r[s]["proved"] is None)
    cert["wall"] = round(time.time() - t0, 3)
    return cert


def check_contains(cert, encoding):
    """Containment check: a schedule of cost <= U (its encoding) must satisfy every proved endpoint and
    every restriction. A violation means the bounds are unsound for this instance: raise, never fold."""
    bad = violations(cert, encoding)
    if bad:
        raise AssertionError(f"UNSOUND bounds on {cert['instance']} at U={cert['U']}: {bad[:5]}")


def violations(cert, encoding):
    """What an encoding of a schedule of cost <= U violates among the proved bounds (empty if none)."""
    bad = []
    for name, r in cert["endpoints"].items():
        k = sum(1 for s in r["sites"] if encoding[s] == r["enc"])
        lo, hi = r["min"]["proved"], r["max"]["proved"]
        if (lo is not None and k < lo) or (hi is not None and k > hi):
            bad.append(f"{name} = {k} outside [{lo}, {hi}]")
    for sid, encs in cert["restrictions"].get("fix_not", {}).items():
        if encoding[sid] in encs:
            bad.append(f"site {sid} uses excluded {encoding[sid]}")
    for row in cert["restrictions"].get("count_rows", []):
        k = sum(1 for s in row["sites"] if encoding[s] == row["enc"])
        if not row["lo"] <= k <= row["hi"]:
            bad.append(f"row {row['name']} = {k} outside [{row['lo']}, {row['hi']}]")
    return bad
