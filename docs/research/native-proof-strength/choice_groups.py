"""Find exact producer ORs among a certified uniform-weight set of optional issues."""

from collections import Counter, defaultdict

from endpoint import require


def choice_groups(model, optional):
    """Find a partition from guarded linear rows, independent of operation names."""
    require(optional and len(set(optional.values())) == 1 and min(optional.values()) > 0, "expected uniform charges")
    require(
        all(i >= 0 and list(model.variables[i].domain) == [0, 1] for i in optional),
        "expected positive Boolean presence literals",
    )
    on = defaultdict(set)
    off = defaultdict(set)
    for row in model.constraints:
        if len(row.enforcement_literal) != 1 or not row.HasField("linear"):
            continue
        guard = row.enforcement_literal[0]
        if max(guard, ~guard) not in optional:
            continue
        terms = row.linear
        if (
            not terms.vars
            or not terms.domain
            or not all(k == 1 for k in terms.coeffs)
            or not all(i in optional for i in terms.vars)
        ):
            continue
        members = frozenset(terms.vars)
        if guard >= 0 and terms.domain[0] >= 1:
            on[guard].add(members)
        if guard < 0 and list(terms.domain) == [0, 0]:
            off[~guard].add(members)

    groups = {}
    for owner in sorted(on):
        matching = on[owner] & off[owner]
        if not matching:
            continue
        require(len(matching) == 1, "multiple group definitions for an owner")
        (groups[owner],) = matching
    coverage = Counter(i for members in groups.values() for i in members)
    require(not (coverage.keys() & groups.keys()), "owner overlaps consumer")
    require(set(optional) == coverage.keys() | groups.keys(), "group partition omits a charged guard")
    require(all(count == 1 for count in coverage.values()), "consumer belongs to multiple groups")
    return groups


def group_summary(model, groups, budget):
    """Summarize the implied integer bounds for the optional positive-budget case."""
    return {
        "group_size_histogram": dict(sorted(Counter(map(len, groups.values())).items())),
        "shared_group_owners": [
            {"id": owner, "name": model.variables[owner].name, "members": len(members)}
            for owner, members in groups.items()
            if len(members) > 1
        ],
        "active_group_upper": budget // 2,
        "active_consumer_upper": max(0, budget - 1),
    }


def add_group_budgets(model, groups, budget, horizon_guard):
    from optimizer import MIN, linear

    consumers = sorted(i for members in groups.values() for i in members)
    linear(model, "guarded_active_producer_budget", [(i, 1) for i in groups], MIN, budget // 2, horizon_guard)
    linear(model, "guarded_active_consumer_budget", [(i, 1) for i in consumers], MIN, max(0, budget - 1), horizon_guard)
