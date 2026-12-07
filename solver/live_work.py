"""Bounds for replacing groups of results in a weighted dependency graph."""

from collections import Counter, defaultdict
from math import isfinite


def reach(starts, parents, stops):
    live = set()
    stack = list(starts)
    while stack:
        node = stack.pop()
        if node in live or node in stops:
            continue
        live.add(node)
        stack.extend(parents[node])
    return live


def minimum_granted_groups(
    parents, roots, always_free, groups, weights, target_units, budget, *, replacement_costs=None
):
    """Minimum groups whose free results permit the live work to meet a budget.

    Nodes can be any hashable ID, and group labels must be sortable. Shared
    ancestors are charged once if any original group that needs them remains.
    Candidate groups must be disjoint and non-nested on the live graph.
    Optional nonnegative per-group costs charge for producing each replacement.
    """
    from ortools.sat.python import cp_model

    if not isfinite(budget) or budget <= 0 or type(target_units) is not int:
        raise ValueError("expected an integer work target and a positive deterministic budget")
    if (
        not groups
        or any(not ports for ports in groups.values())
        or len(set.union(*groups.values())) != sum(map(len, groups.values()))
    ):
        raise ValueError("expected distinct nonempty groups")
    if any(type(w) is not int or w < 0 for w in weights.values()):
        raise ValueError("work must be a nonnegative integer")
    if replacement_costs is not None and (
        replacement_costs.keys() != groups.keys()
        or any(type(w) is not int or w < 0 for w in replacement_costs.values())
    ):
        raise ValueError("expected one nonnegative integer cost per group")
    weight = weights.__getitem__
    base = reach(roots, parents, always_free)
    all_ports = set.union(*groups.values())
    fixed = reach(roots, parents, always_free | all_ports)
    supporters = defaultdict(set)
    for group, ports in groups.items():
        ancestors = reach(ports & base, parents, always_free | fixed)
        if ancestors.intersection(all_ports - ports):
            raise ValueError("grantable groups are not an antichain")
        for ref in ancestors:
            supporters[ref].add(group)
    if fixed | supporters.keys() != base:
        raise ValueError("incomplete support partition")

    def charge(refs):
        return sum(map(weight, refs))

    floors = Counter()
    for ref, gs in supporters.items():
        if weight(ref):
            floors[tuple(sorted(gs))] += weight(ref)
    sunk = charge(fixed)
    model = cp_model.CpModel()
    original = {g: model.new_bool_var(f"original_{g}") for g in sorted(groups)}
    priced = []
    for i, (support, units) in enumerate(sorted(floors.items())):
        if len(support) == 1:
            live = original[support[0]]
        else:
            live = model.new_bool_var(f"shared_{i}")
            model.add_max_equality(live, [original[g] for g in support])
        priced.append(units * live)
    costs = replacement_costs or {}
    replacement_work = sum(cost * (1 - original[g]) for g, cost in costs.items())
    model.add(sunk + sum(priced) + replacement_work <= target_units)
    model.minimize(sum(1 - v for v in original.values()))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.INFEASIBLE):
        raise RuntimeError(f"unresolved grant frontier: {solver.status_name(status)}")
    grants = None
    actual = None
    total = None
    if status == cp_model.OPTIMAL:
        grants = [g for g in sorted(groups) if not solver.boolean_value(original[g])]
        free = always_free.union(*(groups[g] for g in grants))
        actual = charge(reach(roots, parents, free))
        expected = sunk + sum(units for support, units in floors.items() if set(support) - set(grants))
        total = actual + sum(costs.get(g, 0) for g in grants)
        if actual != expected or total > target_units:
            raise ValueError("returned grant set does not pass the source slice")
    return {
        "groups": len(groups),
        "all_granted_work": sunk,
        "no_grants_work": charge(base),
        "supports": [{"groups": list(k), "units": v} for k, v in sorted(floors.items())],
        "status": solver.status_name(status),
        "minimum_groups": len(grants) if grants is not None else None,
        "witness": grants,
        "witness_remaining_work": actual,
        **({"witness_total_work": total} if replacement_costs is not None else {}),
        "deterministic": solver.response_proto.deterministic_time,
    }
