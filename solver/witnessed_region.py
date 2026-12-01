"""Find a small scheduling region that can advance a named consumer of a witnessed instance."""

from __future__ import annotations

import argparse
import collections
import json
import math
from pathlib import Path

from ortools.sat.python import cp_model


def witness(instance):
    return {
        s: {"form": v["source_form"], "times": dict(v["source_times"])} for s, v in instance["sites"].items()
    }


def usage(site, placement):
    used = collections.Counter()
    for unit in site["forms"][placement["form"]]:
        times = {placement["times"][a] for a in unit["atoms"]}
        if len(times) != 1 or not times.issubset(unit["ticks"]):
            raise ValueError("an issue unit must use a single allowed time")
        t = times.pop()
        for resource, demand in unit["use"].items():
            used[t, resource] += demand
    return used


def validate(instance, schedule, *, capacities=True):
    """Independent arithmetic check of modes, resources and precedence."""
    sites = instance["sites"]
    if set(sites) != set(schedule):
        raise ValueError("schedule sites differ from instance")
    owners, times, load = {}, {}, collections.Counter()
    caps = instance["capacities"]
    if any(not isinstance(v, int) or v < 0 for v in caps.values()):
        raise ValueError("capacities must be nonnegative integers")
    for s, site in sites.items():
        atoms = set(site["source_times"])
        if not atoms or atoms.intersection(owners):
            raise ValueError("each atom must have exactly one owning site")
        owners.update(dict.fromkeys(atoms, s))
        if set(schedule[s]["times"]) != atoms:
            raise ValueError(f"missing atom time at {s}")
        if any(not isinstance(t, int) or t < 0 for t in schedule[s]["times"].values()):
            raise ValueError("scheduled atom times must be nonnegative integers")
        times.update(schedule[s]["times"])
        for form in site["forms"].values():
            covered = [a for unit in form for a in unit["atoms"]]
            if len(covered) != len(atoms) or set(covered) != atoms:
                raise ValueError(f"form must partition the atoms of {s}")
            for unit in form:
                if (
                    not unit["atoms"]
                    or not unit["ticks"]
                    or len(unit["ticks"]) != len(set(unit["ticks"]))
                    or any(not isinstance(t, int) or t < 0 for t in unit["ticks"])
                ):
                    raise ValueError("invalid issue unit or time domain")
                if any(r not in caps or not isinstance(n, int) or n < 0 for r, n in unit["use"].items()):
                    raise ValueError("invalid resource demand")
        load.update(usage(site, schedule[s]))
    for src, dst, lag in instance["edges"]:
        if not isinstance(lag, int) or lag < 0 or times[dst] < times[src] + lag:
            raise ValueError(f"precedence fails on {(src, dst, lag)}")
    enforced = set(caps) if capacities is True else set(capacities or ())
    if any(r in enforced and n > caps[r] for (_, r), n in load.items()):
        raise ValueError("resource capacity exceeded")
    return owners, load


def solve(instance, active, objective, *, capacities=True, limit=5):
    sites = instance["sites"]
    source = witness(instance)
    owners, _ = validate(instance, source)
    goal = instance["goal"]["atom"]
    model = cp_model.CpModel()
    choices, times, demands, changed = {}, {}, collections.defaultdict(list), {}
    for s, site in sites.items():
        if s not in active:
            times.update(source[s]["times"])
            for column, n in usage(site, source[s]).items():
                demands[column].append(n)
            continue
        forms = site["forms"]
        selected = {f: model.new_bool_var(f"{s}/{f}") for f in forms}
        choices[s] = selected
        model.add_exactly_one(selected.values())
        clock = collections.defaultdict(list)
        for f, units in forms.items():
            for unit in units:
                at = {t: model.new_bool_var("") for t in unit["ticks"]}
                model.add(sum(at.values()) == selected[f])
                for atom in unit["atoms"]:
                    clock[atom].extend(t * x for t, x in at.items())
                for resource, n in unit["use"].items():
                    for t, x in at.items():
                        demands[t, resource].append(n * x)
        for atom, parts in clock.items():
            times[atom] = sum(parts)
        if objective == "support" and s != owners[goal]:
            changed[s] = model.new_bool_var(f"changed/{s}")
            pin = changed[s].Not()
            model.add(selected[source[s]["form"]] == 1).only_enforce_if(pin)
            for atom, tick in source[s]["times"].items():
                model.add(times[atom] == tick).only_enforce_if(pin)
    for src, dst, lag in instance["edges"]:
        if owners[src] in active or owners[dst] in active:
            model.add(times[src] + lag <= times[dst])
    enforced = set(instance["capacities"]) if capacities is True else set(capacities or ())
    for (_, resource), terms in demands.items():
        if resource in enforced and any(not isinstance(term, int) for term in terms):
            model.add(sum(terms) <= instance["capacities"][resource])
    if objective == "support":
        model.add(times[goal] <= instance["goal"]["deadline"])
        model.minimize(sum(changed.values()))
    else:
        model.minimize(times[goal])
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = limit
    status = solver.solve(model)
    stats = {
        "status": solver.status_name(status),
        "variables": len(model.proto.variables),
        "constraints": len(model.proto.constraints),
    }
    if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        return stats, None
    plan = dict(source)
    for s, forms in choices.items():
        form = next(f for f, v in forms.items() if solver.value(v))
        plan[s] = {"form": form, "times": {a: solver.value(times[a]) for a in sites[s]["source_times"]}}
    validate(instance, plan, capacities=capacities)
    stats.update(value=round(solver.objective_value), lower=math.ceil(solver.best_objective_bound))
    return stats, plan


def analyse(instance, *, boundary_check=None, limit=5):
    """Return the scoped bounds and an independently validated witness.

    boundary_check(source, selected) may materialize schedules and compare their complete
    transfer using application semantics. Without it results carry only scheduling validity.
    """
    source = witness(instance)
    owners, _ = validate(instance, source)
    atom = instance["goal"]["atom"]
    deadline = instance["goal"]["deadline"]
    if not isinstance(deadline, int):
        raise TypeError("deadline must be an integer tick")
    target = owners[atom]
    pressure = instance["goal"].get("pressure", {})
    if pressure and (
        pressure.get("resource") not in instance["capacities"] or not isinstance(pressure.get("tick"), int)
    ):
        raise ValueError("pressure hint requires a known resource and integer tick")
    sites = instance["sites"]
    eligible = {
        s
        for s, v in sites.items()
        if len(v["forms"]) > 1 or any(len(u["ticks"]) > 1 for f in v["forms"].values() for u in f)
    } | {target}
    report = {
        "incumbent_retained": True,
        "incumbent_time": source[target]["times"][atom],
        "eligible_sites": len(eligible),
        "deadline": deadline,
        "steps": [],
    }
    if boundary_check and not boundary_check(source, source):
        raise ValueError("source fails application boundary check")
    relaxed, _ = solve(instance, eligible, "earliest", capacities=False, limit=limit)
    report["resource_relaxation"] = relaxed
    broad = None
    candidate = None
    active = {target}
    while True:
        exact, plan = solve(instance, active, "earliest", limit=limit)
        step = {"active": sorted(active), "restricted": exact}
        report["steps"].append(step)
        if plan is None:
            # Even a short solve budget retains the checked input schedule.
            plan = source
        if plan[target]["times"][atom] <= deadline:
            if broad is None:
                broad = {"status": "OPTIMAL", "value": 0, "lower": 0}
            break
        if relaxed.get("lower", 0) > deadline:
            broad = {"status": "INFEASIBLE", "reason": "resource relaxation excludes deadline"}
            break
        if broad is None:
            broad, candidate = solve(instance, eligible, "support", limit=limit)
            if candidate is None:
                break
            support = {s for s in eligible - {target} if candidate[s] != source[s]}
        pending = support - active
        if not pending or exact["status"] != "OPTIMAL":
            # The broad solve may already have an independently checkable witness.
            plan = candidate
            break
        required = [
            (src, dst, lag)
            for src, dst, lag in instance["edges"]
            if owners[src] in pending
            and owners[dst] in active
            and source[owners[src]]["times"][src] + lag > candidate[owners[dst]]["times"][dst]
        ]
        if required:
            src, dst, lag = min(required)
            grow = owners[src]
            reason = {
                "kind": "precedence",
                "edge": [src, dst, lag],
                "pinned_producer": source[grow]["times"][src],
                "required_consumer": candidate[owners[dst]]["times"][dst],
            }
        else:
            # Relax each releasable resource individually. Only advertise a resource
            # blocker when that relaxation reaches the deadline and the selected
            # collateral change frees an actually overloaded column.
            grow = min(pending)
            reason = {"kind": "joint_support", "minimum_certificate": broad["status"]}

            def pressure_order(s, candidate=candidate):
                column = (pressure.get("tick"), pressure.get("resource"))
                freed = usage(sites[s], source[s])[column] - usage(sites[s], candidate[s])[column]
                return -freed, s

            for s in sorted(pending, key=pressure_order):
                old = usage(sites[s], source[s])
                new = usage(sites[s], candidate[s])
                released = {k for k in old if old[k] > new[k]}
                for resource in sorted(
                    {r for _, r in released}, key=lambda r: (r != pressure.get("resource"), r)
                ):
                    enforced = set(instance["capacities"]) - {resource}
                    free, uncapacitated = solve(
                        instance, active, "earliest", capacities=enforced, limit=limit
                    )
                    if uncapacitated is None or uncapacitated[target]["times"][atom] > deadline:
                        continue
                    _, loads = validate(instance, uncapacitated, capacities=enforced)
                    columns = [
                        {"tick": t, "resource": r, "load": loads[t, r], "capacity": instance["capacities"][r]}
                        for t, r in sorted(released)
                        if loads[t, r] > instance["capacities"][r]
                    ]
                    if columns:
                        grow = s
                        reason = {"kind": "capacity", "relaxation": free, "columns": columns}
                        break
                if reason["kind"] == "capacity":
                    break
        if reason["kind"] == "joint_support" and broad["status"] != "OPTIMAL":
            plan = candidate
            break
        step["widen"] = dict(site=grow, **reason)
        active.add(grow)
    validate(instance, plan)
    report["minimum_collateral_for_deadline"] = broad
    report["selected_time"] = plan[target]["times"][atom]
    lower = relaxed.get("lower", 0)
    if broad["status"] == "INFEASIBLE":
        lower = max(lower, deadline + 1)
    report["consumer_time_in_supplied_envelope"] = {"lower": lower, "upper": report["selected_time"]}
    report["changed_sites"] = {s: p for s, p in plan.items() if p != source[s]}
    report["transfer"] = "unchecked"
    if boundary_check:
        if not boundary_check(source, plan):
            raise ValueError("selected schedule fails application boundary check")
        report["transfer"] = "independently checked"
    return report, plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("instance", type=Path)
    parser.add_argument("--schedule", type=Path)
    args = parser.parse_args()
    report, plan = analyse(json.loads(args.instance.read_text()))
    print(json.dumps(report, indent=2))
    if args.schedule:
        args.schedule.write_text(json.dumps(plan, indent=2))


if __name__ == "__main__":
    main()
