"""Exact fixed-program resource prices for replacing sets of consumer edges."""

from collections import Counter
from graphlib import TopologicalSorter
from math import isfinite


def live_work(parents, roots, groups, weights, replaced):
    """Direct reaching-definition walk, independent of the symbolic projection."""
    pending = list(roots)
    live = set()
    while pending:
        node = pending.pop()
        if node in live:
            continue
        live.add(node)
        pending.extend(p for p in parents[node] if groups.get((node, p)) not in replaced)
    return sum(weights[node] for node in live)


def project(parents, roots, groups, weights):
    """Price issues by the minimal sets of original edges needed to reach them.

    An issue is needed iff some path to an observed result is intact. Keep
    only inclusion-minimal path masks because supersets imply the smaller term.
    Group identifiers are nonnegative bit positions.
    """
    if any(child not in parents or parent not in parents[child] for child, parent in groups):
        raise ValueError("replacement edge absent")
    if not set(roots) <= parents.keys() or weights.keys() != parents.keys():
        raise ValueError("roots and weights must belong to the supplied graph")
    if any(type(w) is not int or w < 0 for w in weights.values()):
        raise ValueError("expected nonnegative integer issue work")
    if any(type(g) is not int or g < 0 for g in groups.values()):
        raise ValueError("expected nonnegative integer selector positions")
    order = TopologicalSorter({n: sorted(parents[n]) for n in sorted(parents)}).static_order()
    needed = {node: {0} if node in roots else set() for node in parents}
    costs = Counter()
    for node in reversed(tuple(order)):
        terms = needed[node]
        if terms and weights[node]:
            costs[tuple(sorted(terms))] += weights[node]
        for p in parents[node]:
            group = groups.get((node, p))
            bit = 0 if group is None else 1 << group
            dst = needed[p]
            for term in terms:
                mask = term | bit
                if any(mask & prev == prev for prev in dst):
                    continue
                dst.difference_update([prev for prev in dst if mask & prev == mask])
                dst.add(mask)
    return costs


def canonical_costs(costs, count):
    """Normalize OR-of-path predicates. The empty OR is false and path zero is always true."""
    if type(count) is not int or count < 0:
        raise ValueError("expected a nonnegative selector count")
    normalized = Counter()
    for terms, weight in costs.items():
        if type(weight) is not int or weight < 0:
            raise ValueError("expected nonnegative integer issue work")
        if any(type(m) is not int or m < 0 or m.bit_length() > count for m in terms):
            raise ValueError("invalid selector mask")
        minimal = []
        for mask in sorted(set(terms)):
            if not any(mask & prior == prior for prior in minimal):
                minimal.append(mask)
        if minimal and weight:
            normalized[tuple(minimal)] += weight
    return normalized


def minimum_changes(costs, count, capacity, budget):
    """Choose the fewest free replacements sufficient for the resource budget."""
    from ortools.sat.python import cp_model

    costs = canonical_costs(costs, count)
    model = cp_model.CpModel()
    kept = [model.new_bool_var(f"original_{i}") for i in range(count)]
    products = {0: 1}
    work = []
    for terms, weight in sorted(costs.items()):
        for mask in terms:
            if mask in products:
                continue
            flags = [flag for i, flag in enumerate(kept) if mask & (1 << i)]
            if len(flags) == 1:
                products[mask] = flags[0]
            else:
                term = model.new_bool_var("path")
                model.add_min_equality(term, flags)
                products[mask] = term
        live = products[terms[0]]
        if len(terms) > 1:
            live = model.new_bool_var("needed")
            model.add_max_equality(live, [products[m] for m in terms])
        work.append(live * weight)
    model.add(sum(work) <= capacity)
    model.minimize(count - sum(kept))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    result = {"status": solver.status_name(status), "dtime": solver.response_proto.deterministic_time}
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        result.update(changed=[i for i, k in enumerate(kept) if not solver.value(k)], bound=solver.best_objective_bound)
    return result


def partition_flags(costs, count, max_width):
    """Pack related selectors together, irrespective of their names or numbering."""
    blocks = {i: frozenset([i]) for i in range(count)}
    # Each path conjunction must be local. Larger ORs of paths may span blocks.
    terms = {term for predicate in costs for term in predicate}
    supports = {union_mask(predicate) for predicate in costs}
    for compulsory, masks in ((True, terms), (False, supports)):
        for mask in sorted(masks, key=lambda m: (m.bit_count(), m)):
            flags = [i for i in range(count) if mask & (1 << i)]
            merged = frozenset().union(*(blocks[i] for i in flags))
            if len(merged) > max_width:
                if compulsory:
                    raise ValueError("a path conjunction crosses the enumeration width")
                continue
            for i in merged:
                blocks[i] = merged
    return sorted({tuple(sorted(b)) for b in blocks.values()})


def union_mask(masks):
    result = 0
    for m in masks:
        result |= m
    return result


def minimum_resource_patterns(resources, count, budget, max_width=4):
    """Enumerate local choices, then count interchangeable blocks.

    Each issue belongs to one block or is charged once if *any* block needs
    it. Two blocks are interchangeable exactly when their available triples
    (number replaced, local work, set of shared issues needed) agree.
    """
    from ortools.sat.python import cp_model

    if not resources or not isfinite(budget) or budget <= 0 or max_width < 1:
        raise ValueError("expected resources, a positive deterministic budget and a positive block width")
    resources = [(canonical_costs(costs, count), limit, fee) for costs, limit, fee in resources]
    for _, limit, unit_cost in resources:
        if type(limit) is not int or type(unit_cost) is not int or unit_cost < 0:
            raise ValueError("expected integer capacity and nonnegative replacement price")
    all_terms = {terms for costs, _, _ in resources for terms in costs}
    blocks = partition_flags(all_terms, count, max_width)
    masks = [sum(1 << i for i in block) for block in blocks]
    local = [[] for _ in blocks]
    shared = []
    for resource, (costs, _, _) in enumerate(resources):
        for terms, weight in sorted(costs.items()):
            if terms == (0,):
                continue
            support = union_mask(terms)
            owners = [i for i, mask in enumerate(masks) if mask & support]
            feature = None
            if len(owners) > 1:
                feature = len(shared)
                shared.append((resource, weight))
            for i in owners:
                local_terms = [t for t in terms if masks[i] & t]
                if any(t & ~masks[i] for t in local_terms):
                    raise ValueError("split path")
                local[i].append((local_terms, resource, weight, feature))

    families = {}
    for block, charges in zip(blocks, local, strict=True):
        options = {}
        for flags in range(1 << len(block)):
            chosen = tuple(v for i, v in enumerate(block) if flags & (1 << i))
            removed = sum(1 << v for v in chosen)
            units = [len(chosen) * fee for _, _, fee in resources]
            features = []
            for terms, resource, weight, feature in charges:
                if any(not (term & removed) for term in terms):
                    if feature is None:
                        units[resource] += weight
                    else:
                        features.append(feature)
            options.setdefault((len(chosen), tuple(units), tuple(features)), chosen)
        signature = tuple(sorted(options))
        families.setdefault(signature, []).append(options)

    model = cp_model.CpModel()
    used = [model.new_bool_var("shared") for _ in shared]
    prices = [[costs.get((0,), 0)] for costs, _, _ in resources]
    for (resource, weight), flag in zip(shared, used, strict=True):
        prices[resource].append(weight * flag)
    number = []
    variables = {}
    for signature, members in families.items():
        counts = []
        for n, units, features in signature:
            k = model.new_int_var(0, len(members), "blocks")
            counts.append(k)
            for price, w in zip(prices, units, strict=True):
                price.append(k * w)
            number.append(k * n)
            for f in features:
                model.add(k == 0).only_enforce_if(used[f].negated())
        model.add(sum(counts) == len(members))
        variables[signature] = counts
    for price, (_, capacity, _) in zip(prices, resources, strict=True):
        model.add(sum(price) <= capacity)
    model.minimize(sum(number))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    result = {
        "status": solver.status_name(status),
        "dtime": solver.response_proto.deterministic_time,
        "families": len(families),
        "blocks": len(blocks),
        "shared": len(shared),
    }
    if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        chosen = []
        for signature, members in families.items():
            offset = 0
            for option, k in zip(signature, variables[signature], strict=True):
                end = offset + solver.value(k)
                for member in members[offset:end]:
                    chosen.extend(member[option])
                offset = end
            if offset != len(members):
                raise ValueError("incomplete pattern assignment")
        result.update(changed=sorted(chosen), bound=solver.best_objective_bound)
    return result


def minimum_pattern_changes(costs, count, capacity, budget):
    return minimum_resource_patterns([(costs, capacity, 0)], count, budget)
