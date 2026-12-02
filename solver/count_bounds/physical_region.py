"""Project witnessed VLIW issue units into count bounds, then restore exact atom timing."""

from __future__ import annotations

from collections import Counter, defaultdict

from solver import witnessed_region

from . import fold, offline, stage2
from .instance import ENGINES
from .validate import validate


def _clocks(region):
    """Universal atom time bounds over the union of all encoding domains."""
    domains = defaultdict(set)
    for site in region["sites"].values():
        for units in site["forms"].values():
            for unit in units:
                for atom in unit["atoms"]:
                    domains[atom].update(unit["ticks"])
    lo = {a: min(ts) for a, ts in domains.items()}
    hi = {a: max(ts) for a, ts in domains.items()}
    # Lags are nonnegative. A validated source excludes positive-lag cycles.
    for _ in domains:
        changed = False
        for a, b, lag in region["edges"]:
            if lo[b] < lo[a] + lag:
                lo[b] = lo[a] + lag
                changed = True
            if hi[a] > hi[b] - lag:
                hi[a] = hi[b] - lag
                changed = True
        if not changed:
            break
    return lo, hi


def project(region):
    """Return the ordinary count instance, its validated witness, and its absolute time origin."""
    plan = witnessed_region.witness(region)
    witnessed_region.validate(region, plan)
    if set(region["capacities"]) != ENGINES:
        raise ValueError("region requires the five count-bounds slot engines")
    all_units = [u for s in region["sites"].values() for units in s["forms"].values() for u in units]
    if any(len(u["use"]) != 1 or list(u["use"].values()) != [1] for u in all_units):
        raise ValueError("only one physical issue slot per unit is supported")
    start = min(min(u["ticks"]) for u in all_units)
    end = max(max(u["ticks"]) for u in all_units)
    lo, hi = _clocks(region)
    sites, enc, ops, addrs = [], {}, {}, {}
    pinned = Counter()
    # Keep a real last-cycle site in the count model so that its witnessed inclusive
    # cutoff covers every calendar placement. Other fully fixed slots become background.
    last = next((s for s, site in region["sites"].items() if end in site["source_times"].values()), None)
    if last is None:
        raise ValueError("source does not witness the full projection horizon")
    for sid, site in region["sites"].items():
        if (
            sid != last
            and len(site["forms"]) == 1
            and all(len(u["ticks"]) == 1 for u in next(iter(site["forms"].values())))
        ):
            pinned.update(witnessed_region.usage(site, plan[sid]))
            continue
        source = enc[sid] = site["source_form"]
        alts = {}
        for form, units in site["forms"].items():
            body = []
            for j, u in enumerate(units):
                uid = str(j)
                allowed = [t for t in u["ticks"] if all(lo[a] <= t <= hi[a] for a in u["atoms"])]
                # An impossible co-issue is handled by the exact model. Keeping its
                # original release only weakens the count model.
                release = min(allowed or u["ticks"]) - start
                body.append({"id": uid, "engine": next(iter(u["use"])), "words": 0, "release": release})
                if form == source:
                    name = f"{sid}.{form}.{uid}"
                    t = site["source_times"][u["atoms"][0]]
                    ops[name] = {"cycle": t - start, "shifted": False}
                    addrs[name] = 0
            alts[form] = {"ops": body, "out": body[-1]["id"]}
        sites.append({"id": sid, "alts": alts, "baseline": source})
    bg = defaultdict(dict)
    for (t, e), n in pinned.items():
        bg[e][str(t - start)] = n
    instance = {
        "name": "physical issue region",
        "scope": "PINNED physical scratch and memory interface",
        "horizon": end - start + 1,
        "resources": region["capacities"],
        "scratch_words": 0,
        "sites": sites,
        "background": {"usage": dict(bg)},
    }
    source = {"encoding": enc, "ops": ops, "addrs": addrs}
    if not validate(instance, source)["ok"]:
        raise ValueError("physical source is missing from the count projection")
    return instance, source, start


def solve(region, *, use_bounds=True, limit=10):
    """Minimize the original physical consumer time with the standard Stage 2 engine model."""
    from ortools.sat.python import cp_model

    instance, source, start = project(region)
    proof = offline.derive(instance, source) if use_bounds else None
    checked = offline.assess(instance, source, proof) if use_bounds else {}
    branch = dict(checked.get("restrictions", {}))
    pairs = [s["id"] for s in instance["sites"] if set(s["alts"]) == {"packed", "scalar"}]
    if use_bounds and pairs:
        count_rows, count_proofs = offline.resource_count_limits(instance, source, pairs, ("scalar", "packed"))
        branch["count_rows"] = count_rows
        checked.update(restrictions=branch, count_proofs=count_proofs)
    exact_instance = instance
    report = {}
    if use_bounds:
        exact_instance, branch, report = fold.fold(instance, branch)
        if exact_instance is None:
            raise ValueError("checked count restrictions lost their source witness")
    built = stage2.build(exact_instance, branch, upper=instance["horizon"], fold_singletons=True)
    m = built.model
    starts = {op["name"]: op["s"] for op in built.oprecs}
    clocks = {}
    for sid, site in region["sites"].items():
        if sid not in built.enc:
            clocks.update({a: t - start for a, t in site["source_times"].items()})
            continue
        for a in site["source_times"]:
            clocks[a] = m.new_int_var(0, instance["horizon"] - 1, a)
        for form, selected in built.enc[sid].items():
            units = site["forms"][form]
            if selected is not True:
                m.add_hint(selected, int(form == site["source_form"]))
            for j, u in enumerate(units):
                t = starts[f"{sid}.{form}.{j}"]
                domain = cp_model.Domain.from_values([x - start for x in u["ticks"]])
                m.add_linear_expression_in_domain(t, domain).only_enforce_if(selected)
                for a in u["atoms"]:
                    m.add(clocks[a] == t).only_enforce_if(selected)
                if form == site["source_form"]:
                    m.add_hint(t, site["source_times"][u["atoms"][0]] - start)
    for a, b, lag in region["edges"]:
        m.add(clocks[b] >= clocks[a] + lag)
    goal = region["goal"]["atom"]
    m.minimize(clocks[goal])
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.max_deterministic_time = limit
    status = solver.solve(m)
    result = {
        "status": solver.status_name(status),
        "checked": checked,
        "fold": report,
        "sizes": {"variables": len(m.Proto().variables), "constraints": len(m.Proto().constraints)},
    }
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return result, None
    selected = stage2.extract(built, solver)
    if not validate(instance, selected)["ok"]:
        raise ValueError("projected schedule failed validation")
    plan = witnessed_region.witness(region)
    for sid, form in selected["encoding"].items():
        times = {}
        for j, unit in enumerate(region["sites"][sid]["forms"][form]):
            times.update(dict.fromkeys(unit["atoms"], selected["ops"][f"{sid}.{form}.{j}"]["cycle"] + start))
        plan[sid] = {"form": form, "times": times}
    witnessed_region.validate(region, plan)
    result.update(consumer=start + round(solver.objective_value), lower=start + solver.best_objective_bound)
    return result, plan
