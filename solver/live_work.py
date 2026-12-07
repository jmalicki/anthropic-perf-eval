"""Bounds for replacing groups of results in a weighted dependency graph."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from math import isfinite
from typing import Hashable, Iterable, Mapping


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


def project_word_dependencies(order, inputs, outputs, replacements, *, check_paths=True):
    """Contract selectable operations into zero-work, per-word dependency ports.

    Inputs name reaching versions as (operation, output word) pairs. An entry
    in replacements gives the input versions a furnished output still needs.
    Other outputs of a replaced operation are available without prerequisites.
    Unreplaced operations issue atomically. The result maps each real issue to
    the real predecessors that must already have issued.

    If check_paths is set, also check that retaining an original operation can
    only strengthen the projected timing graph. A check sees all earlier ports
    in their contracted form. This is a timing check on named dependencies.
    The caller must establish the semantic validity of the replacement itself.
    """
    bits = {}
    if check_paths:
        sources = {v for ports in replacements.values() for deps in ports.values() for v in deps}
        bits = {v: 1 << i for i, v in enumerate(sources)}
    visited = set()
    paths = {}
    writers = {}
    projected = {}
    for node in order:
        if node in visited:
            raise ValueError("duplicate operation in projection order")
        visited.add(node)
        previous = inputs[node]
        real = set()
        seen = 0
        for version in previous:
            if version not in writers:
                raise ValueError("original operand has no earlier word version")
            real.update(writers[version])
            if check_paths:
                seen |= paths[version]
        ports = replacements.get(node)
        if ports is None:
            projected[node] = real
        elif ports.keys() - outputs[node]:
            raise ValueError("replacement names an unknown output word")
        for word in outputs[node]:
            result = node, word
            if ports is None:
                writers[result] = (node,)
                if check_paths:
                    paths[result] = seen | bits.get(result, 0)
                continue
            parents = set()
            inherited = bits.get(result, 0)
            for version in ports.get(word, ()):
                if version not in writers:
                    raise ValueError("replacement requires an unavailable version")
                if check_paths and not seen & bits[version]:
                    raise ValueError("replacement adds a dependency after earlier ports are contracted")
                parents.update(writers[version])
                if check_paths:
                    inherited |= paths[version]
            writers[result] = parents
            if check_paths:
                paths[result] = inherited
    if replacements.keys() - visited:
        raise ValueError("replacement names an unknown operation")
    return projected


@dataclass(frozen=True)
class WorkChoice:
    """Dependencies at the group's ports and unconditional costs of this arm."""

    dependencies: Mapping[Hashable, Iterable[Hashable]]
    work: Mapping[str, int]


def minimum_resource_choices(parents, roots, weights, groups, capacities, budget, *, fixed_choices=None):
    """Minimize changed groups under simultaneous resource capacity limits.

    Each arm supplies all of its group's ports by choosing their incoming
    edges. The first arm must reproduce the source dependencies. Distinct
    groups own distinct ports and may depend on one another. The union of all
    possible edges must be acyclic. An issue incurs its vector of weights once
    if it is reachable from any root under the selected edges. Each selected
    arm's explicit work is charged in addition to those reaching issues.

    Dictionary insertion order determines model order. A witness describes a
    live-work relaxation with no issue calendar, scratch binding or memory
    proof beyond the dependency edges supplied by the caller.
    """
    from ortools.sat.python import cp_model

    keys = parents.keys()
    roots = set(roots)
    if not isfinite(budget) or budget <= 0 or not capacities:
        raise ValueError("expected resource limits and a positive deterministic budget")
    if weights.keys() != keys or not roots <= keys:
        raise ValueError("roots and weights must belong to the graph")

    def checked_work(work):
        if work.keys() - capacities.keys() or any(type(w) is not int or w < 0 for w in work.values()):
            raise ValueError("expected nonnegative integer work for a known resource")

    checked_work(capacities)
    for work in weights.values():
        checked_work(work)

    parents = {node: frozenset(deps) for node, deps in parents.items()}
    union = parents.copy()
    common = parents.copy()
    owners = {}
    alternatives = {}
    fixed_choices = fixed_choices or {}
    if fixed_choices.keys() - groups.keys():
        raise ValueError("unknown pinned choice group")
    for group, arms in groups.items():
        if not arms:
            raise ValueError("expected an original arm")
        names = tuple(arms)
        ports = arms[names[0]].dependencies.keys()
        if not ports or ports - keys or ports & owners.keys():
            raise ValueError("expected nonempty exclusive sets of known ports")
        if group in fixed_choices and fixed_choices[group] not in arms:
            raise ValueError("unknown pinned choice arm")
        for arm in arms.values():
            checked_work(arm.work)
            if arm.dependencies.keys() != ports:
                raise ValueError("every arm must supply the same ports")
        for port in ports:
            deps = tuple(frozenset(arm.dependencies[port]) for arm in arms.values())
            if deps[0] != parents[port]:
                raise ValueError("the first arm must use the original dependencies")
            union[port] = frozenset.union(*deps)
            common[port] = frozenset.intersection(*deps)
            owners[port] = group
            alternatives[port] = deps
    if any(deps - keys for deps in union.values()):
        raise ValueError("dependency is absent from the graph")
    try:
        TopologicalSorter(union).prepare()
    except CycleError as exc:
        raise ValueError("all possible dependencies must form a DAG") from exc

    model = cp_model.CpModel()
    selected = {}
    for group_index, (group, arms) in enumerate(groups.items()):
        flags = {arm: model.new_bool_var(f"arm_{group_index}_{i}") for i, arm in enumerate(arms)}
        model.add_exactly_one(flags.values())
        if group in fixed_choices:
            model.add(flags[fixed_choices[group]] == 1)
        selected[group] = flags

    possible = reach(roots, union, set())
    mandatory = reach(roots, common, set())
    ordinal = {node: i for i, node in enumerate(parents)}
    live = {
        node: 1 if node in mandatory else model.new_bool_var(f"live_{ordinal[node]}")
        for node in parents
        if node in possible
    }
    requirements = defaultdict(list)
    for child in live:
        for parent in sorted(common[child] - mandatory, key=ordinal.__getitem__):
            requirements[parent].append(live[child])
        if child not in owners:
            continue
        flags = tuple(selected[owners[child]].values())
        gated = {}
        for parent in sorted(union[child] - common[child] - mandatory, key=ordinal.__getitem__):
            mask = tuple(i for i, deps in enumerate(alternatives[child]) if parent in deps)
            if mask not in gated:
                active = flags[mask[0]]
                if len(mask) > 1:
                    active = model.new_bool_var(f"arm_subset_{ordinal[child]}_{len(gated)}")
                    model.add_max_equality(active, [flags[i] for i in mask])
                if child in mandatory:
                    gated[mask] = active
                else:
                    needed = model.new_bool_var(f"edge_{ordinal[child]}_{len(gated)}")
                    model.add(needed <= live[child])
                    model.add(needed <= active)
                    model.add(needed >= live[child] + active - 1)
                    gated[mask] = needed
            requirements[parent].append(gated[mask])
    for node in live:
        if node not in mandatory:
            model.add_max_equality(live[node], requirements[node])

    resource_work = {resource: [] for resource in capacities}
    for node, flag in live.items():
        for resource, cost in weights[node].items():
            if cost:
                resource_work[resource].append(cost * flag)
    for group, arms in groups.items():
        for arm, choice in arms.items():
            for resource, cost in choice.work.items():
                if cost:
                    resource_work[resource].append(cost * selected[group][arm])
    for resource, capacity in capacities.items():
        model.add(sum(resource_work[resource]) <= capacity)
    changed = sum(1 - next(iter(flags.values())) for flags in selected.values())
    model.minimize(changed)

    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    if status == cp_model.MODEL_INVALID:
        raise ValueError(solver.response_proto.solution_info)
    result = {
        "status": solver.status_name(status),
        "deterministic": solver.response_proto.deterministic_time,
        "minimum_changes": None,
        "change_bound": None,
        "witness": None,
    }
    if status == cp_model.UNKNOWN:
        result["change_bound"] = int(solver.best_objective_bound)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return result

    arms = {g: next(a for a, flag in opts.items() if solver.boolean_value(flag)) for g, opts in selected.items()}
    witness_graph = parents.copy()
    arm_work = Counter()
    for group, arm in arms.items():
        choice = groups[group][arm]
        index = tuple(groups[group]).index(arm)
        for port in choice.dependencies:
            witness_graph[port] = alternatives[port][index]
        arm_work.update(choice.work)
    reached = reach(roots, witness_graph, set())
    actual = Counter()
    for node in reached:
        actual.update(weights[node])
    total = {resource: actual[resource] + arm_work[resource] for resource in capacities}
    difference = {g: arm for g, arm in arms.items() if arm != next(iter(groups[g]))}
    if (
        reached != {node for node, flag in live.items() if solver.value(flag)}
        or any(count > capacities[resource] for resource, count in total.items())
        or solver.value(changed) != len(difference)
    ):
        raise ValueError("resource witness does not match the source graph")
    result.update(
        minimum_changes=len(difference) if status == cp_model.OPTIMAL else None,
        change_bound=int(solver.best_objective_bound),
        witness={
            "changes": difference,
            "issued": {resource: actual[resource] for resource in capacities},
            "replacement": {resource: arm_work[resource] for resource in capacities},
            "total": total,
            "live_nodes": len(reached),
        },
    )
    return result
