"""Prove one end-clock floor across programs selected by an exactly-one row."""

from collections import Counter, defaultdict
from graphlib import TopologicalSorter
from hashlib import sha256
from itertools import pairwise

from ._model import load_model, snapshot
from .choice_windows import _arcs
from .issue_bounds import issue_windows
from .resource_lags import ZERO, _known_values, _paths, _replay_steps, _resource, _strongest_window_step, _valid_pair


def _presence_facts(clauses, choices):
    facts = set(choices)
    while True:
        before = len(facts)
        for guards, literals in clauses:
            if guards <= facts:
                unresolved = [lit for lit in literals if ~lit not in facts]
                if len(unresolved) == 1:
                    facts.add(unresolved[0])
        if len(facts) == before:
            return facts


def _choice_literals(model, exactly_one):
    if type(exactly_one) is not int or not 0 <= exactly_one < len(model.constraints):
        raise ValueError("invalid exactly-one row")
    row = model.constraints[exactly_one]
    if row.enforcement_literal or not row.HasField("exactly_one") or not row.exactly_one.literals:
        raise ValueError("expected a nonempty unconditional exactly-one row")
    literals = list(row.exactly_one.literals)
    if len({lit if lit >= 0 else ~lit for lit in literals}) != len(literals):
        raise ValueError("choice arms must use distinct Boolean variables")
    return literals


def _clauses(model):
    clauses = []
    for row in model.constraints:
        guard = frozenset(row.enforcement_literal)
        if row.HasField("bool_or"):
            clauses.append((guard, tuple(row.bool_or.literals)))
        elif row.HasField("bool_and"):
            clauses.extend((guard, (lit,)) for lit in row.bool_and.literals)
    return clauses


def _finish_clocks(arcs, end, transitive):
    if not transitive:
        return {u for u, v, lag in arcs if v == end and lag >= 1 and u != end}
    # A whole path of nonnegative lags proves completion when at least
    # one edge is strict. The strict edge may precede a zero-lag link
    # from a private arm's end clock to the objective.
    predecessors = defaultdict(list)
    for u, v, lag in arcs:
        if lag >= 0 and u != end:
            predecessors[v].append((u, lag >= 1))
    seen = {(end, False)}
    pending = [(end, False)]
    while pending:
        clock, strict = pending.pop()
        for before, edge_strict in predecessors[clock]:
            state = (before, strict or edge_strict)
            if state not in seen:
                seen.add(state)
                pending.append(state)
    return {clock for clock, strict in seen if strict}


def _components(nodes, arcs):
    """Map each node to the sorted tuple of its strongly connected component."""
    succ = defaultdict(list)
    for u, v, _ in arcs:
        succ[u].append(v)
    index, low, stack, on_stack, result = {}, {}, [], set(), {}
    for root in sorted(nodes):
        if root in index:
            continue
        work = [(root, iter(succ[root]))]
        index[root] = low[root] = len(index)
        stack.append(root)
        on_stack.add(root)
        while work:
            node, children = work[-1]
            for child in children:
                if child not in index:
                    index[child] = low[child] = len(index)
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(succ[child])))
                    break
                if child in on_stack:
                    low[node] = min(low[node], index[child])
            else:
                work.pop()
                if work:
                    parent = work[-1][0]
                    low[parent] = min(low[parent], low[node])
                if low[node] == index[node]:
                    members = []
                    while True:
                        member = stack.pop()
                        on_stack.discard(member)
                        members.append(member)
                        if member == node:
                            break
                    component = tuple(sorted(members))
                    for member in members:
                        result[member] = component
    return result


def _positive_cycle(components, arcs):
    """Return a closed clock walk with positive total lag, or None.

    All arcs here have nonnegative lag, so a positive arc inside a strongly
    connected component closes a positive cycle with any path back.
    """
    inside = defaultdict(list)
    for u, v, _ in arcs:
        if components[u] == components[v]:
            inside[u].append(v)
    for u, v, lag in arcs:
        if lag > 0 and components[u] == components[v]:
            parent = {v: None}
            pending = [v]
            while u not in parent:
                node = pending.pop(0)
                for child in inside[node]:
                    if child not in parent:
                        parent[child] = node
                        pending.append(child)
            path = [u]
            while path[-1] != v:
                path.append(parent[path[-1]])
            return [u, *reversed(path)]
    return None


def _component_dependencies(jobs, components, arcs):
    """Acyclic predecessor maps {clock: {pred: lag}} over zero-lag components.

    Clocks in one zero-lag component are equal under the arm, so an arc into or
    out of one member holds for every member. The strongest lag per ordered
    component pair is kept, in order of the pair's first arc, and each pair is
    expanded once. Every map then has the same keys, values and insertion order
    as expanding each arc separately. Between singleton components this is
    exactly the original arc.
    """
    pair_lags = {}
    for before, after, lag in arcs:
        if components[before] == components[after]:
            continue  # a zero-lag arc inside a component; the chain below keeps it
        pair = components[before], components[after]
        pair_lags[pair] = max(pair_lags.get(pair, lag), lag)
    dependencies = {clock: {} for clock in jobs}
    for (sources, targets), lag in pair_lags.items():
        for target in targets:
            pred = dependencies[target]
            for source in sources:
                pred[source] = max(pred.get(source, 0), lag)
    for members in sorted(set(components.values())):
        # The equalities become one chain of zero-lag arcs, which is acyclic.
        # Dropping the reverse direction is a relaxation: the release and tail
        # bounds see every member, but not that they share one tick.
        for first, second in pairwise(members):
            dependencies[second].setdefault(first, 0)
    return dependencies


def _arm(model, end, resources, arcs, literal, facts, implied_clocks):
    fixed = {lit if lit >= 0 else ~lit: int(lit >= 0) for lit in facts}
    active = set().union(*(edges for guard, edges in arcs.items() if guard <= facts))
    finishes = _finish_clocks(active, end, implied_clocks)
    jobs = {}
    capacities = {}
    for resource in resources:
        capacity, candidates = _resource(model, resource, fixed)
        capacities[resource] = capacity
        for member, (clock, offset) in sorted(candidates.items()):
            if offset == 0 and clock in finishes:
                # One real interval per distinct start clock suffices. Other
                # demands on the same clock can be omitted as a relaxation.
                jobs.setdefault(clock, (resource, member))
    arcs_between_jobs = [
        (before, after, lag)
        for before, after, lag in sorted(active)
        if lag >= 0 and before in jobs and after in jobs and before != after
    ]
    components = _components(jobs, arcs_between_jobs)
    cycle = _positive_cycle(components, arcs_between_jobs)
    if cycle is not None:
        # The arm's own arcs force some clock strictly after itself, so the arm
        # has no solution and contributes no floor.
        return {"literal": literal, "positive_cycle": cycle, "floor": None}
    dependencies = _component_dependencies(jobs, components, arcs_between_jobs)
    clocks = list(TopologicalSorter(dependencies).static_order())
    positions = {clock: i for i, clock in enumerate(clocks)}
    predecessors = [{positions[p]: lag for p, lag in dependencies[c].items()} for c in clocks]
    engines = [jobs[c][0] for c in clocks]
    # All selected starts and the end are translated by the same amount.
    origin = min((model.variables[c].domain[0] for c in clocks), default=0)
    floor = model.variables[end].domain[0]
    heads, tails, finish = [], [], 0
    if clocks:
        heads, tails, finish = issue_windows(predecessors, engines, capacities)
        floor = max(floor, origin + finish, *(origin + a + b + 1 for a, b in zip(heads, tails, strict=True)))
    return {
        "literal": literal,
        "origin": origin,
        "starts": clocks,
        "intervals": [jobs[c][1] for c in clocks],
        "release_offsets": heads,
        "trailing_ticks": tails,
        "end_window_length": finish,
        "floor": floor,
    }


def case_issue_floor(source, *, end, exactly_one, cumulatives, implied_clocks=False):
    """Return a JSON-serializable certificate for a direct makespan minimization."""
    from ortools.sat import cp_model_pb2

    data = snapshot(source)
    model = cp_model_pb2.CpModelProto.FromString(data)
    load_model(model)
    resources = list(cumulatives)
    if any(type(i) is not int or not 0 <= i < len(model.constraints) for i in resources):
        raise ValueError("invalid cumulative row")
    resources = sorted(set(resources))
    if type(end) is not int or not 0 <= end < len(model.variables):
        raise ValueError("invalid end clock")
    objective = model.objective
    if (list(objective.vars), list(objective.coeffs), objective.offset, objective.scaling_factor) != ([end], [1], 0, 1):
        raise ValueError("expected direct minimization of end")
    literals = _choice_literals(model, exactly_one)
    if type(implied_clocks) is not bool:
        raise ValueError("implied_clocks must be a boolean")
    clauses = _clauses(model) if implied_clocks else []
    arcs = _arcs(model)
    arms = []
    for selected in literals:
        facts = {lit if lit == selected else ~lit for lit in literals}
        arms.append(_arm(model, end, resources, arcs, selected, _presence_facts(clauses, facts), implied_clocks))
    feasible = [a["floor"] for a in arms if a["floor"] is not None]
    if not feasible:
        raise ValueError("every arm has a positive-lag cycle; the model is infeasible")
    return {
        **({"implied_clocks": True} if implied_clocks else {}),
        "source_sha256": sha256(data).hexdigest(),
        "end": end,
        "exactly_one": exactly_one,
        "cumulatives": resources,
        "arms": arms,
        "floor": min(feasible),
    }


def apply_case_issue_floor(source, certificate):
    """Replay the source derivation, then return binary proto with one added row."""
    from ortools.sat import cp_model_pb2

    data = snapshot(source)
    verified = case_issue_floor(
        data,
        end=certificate["end"],
        exactly_one=certificate["exactly_one"],
        cumulatives=certificate["cumulatives"],
        implied_clocks=certificate.get("implied_clocks", False),
    )
    if verified != certificate:
        raise ValueError("case floor certificate does not reproduce on this source")
    model = cp_model_pb2.CpModelProto.FromString(data)
    row = model.constraints.add().linear
    row.vars.append(verified["end"])
    row.coeffs.append(1)
    row.domain.extend([verified["floor"], (1 << 63) - 1])
    load_model(model)
    return model.SerializeToString(deterministic=True)


def choice_resource_span(source, *, before, after, exactly_one, cumulatives):
    """Prove a lower bound on after - before separately in every arm of one choice.

    Anchors are integer variable indices, or -1 for zero. Each case uses unit
    propagation on source clauses and the best single unit-resource window on
    the supplied cumulatives. Its bound can also follow from a difference path.
    No assumption about the objective or the names of variables is needed.
    """
    from ortools.sat import cp_model_pb2

    data = snapshot(source)
    model = cp_model_pb2.CpModelProto.FromString(data)
    load_model(model)
    if not _valid_pair(before, after, model):
        raise ValueError("expected distinct source and target clock indices")
    literals = _choice_literals(model, exactly_one)
    resources = list(cumulatives)
    if any(type(index) is not int for index in resources):
        raise ValueError("expected cumulative row indices")
    resources = sorted(set(resources))
    clauses = _clauses(model)
    arms = []
    for literal in literals:
        selected = {lit if lit == literal else ~lit for lit in literals}
        guards = sorted(_presence_facts(clauses, selected))
        fixed = _known_values(model, guards)
        paths = _paths(model, fixed)
        step = _strongest_window_step(paths, before, after, ((i, _resource(model, i, fixed)) for i in resources))
        witnesses = _replay_steps(model, fixed, paths, [step]) if step is not None else ()
        lag = paths.distances(before, reverse=False)[after]
        windows = [
            {
                "cumulative": w.step.resource_row,
                "capacity": w.capacity,
                "release": w.release,
                "tail": w.tail,
                "intervals": list(w.jobs),
            }
            for w in witnesses
        ]
        arms.append({"literal": literal, "implied_literals": guards, "lag": lag, "windows": windows})
    return {
        "source_sha256": sha256(data).hexdigest(),
        "before": before,
        "after": after,
        "exactly_one": exactly_one,
        "cumulatives": resources,
        "arms": arms,
        "minimum_lag": min(a["lag"] for a in arms),
    }


def apply_choice_resource_span(source, certificate):
    """Recheck a choice-span certificate and append its selector-dependent linear row."""
    from ortools.sat import cp_model_pb2

    data = snapshot(source)
    params = {key: certificate[key] for key in ("before", "after", "exactly_one", "cumulatives")}
    proof = choice_resource_span(data, **params)
    if proof != certificate:
        raise ValueError("choice span certificate does not reproduce on this source")
    terms = Counter()
    if proof["after"] != ZERO:
        terms[proof["after"]] += 1
    if proof["before"] != ZERO:
        terms[proof["before"]] -= 1
    minimum = proof["minimum_lag"]
    lower = minimum
    for arm in proof["arms"]:
        lit = arm["literal"]
        extra = arm["lag"] - minimum
        if lit >= 0:
            terms[lit] -= extra
        else:
            # The charge for this arm is extra * (1 - variable).
            lower += extra
            terms[~lit] += extra

    model = cp_model_pb2.CpModelProto.FromString(data)
    row = model.constraints.add().linear
    for var, coeff in sorted(terms.items()):
        if coeff:
            row.vars.append(var)
            row.coeffs.append(coeff)
    row.domain.extend([lower, (1 << 63) - 1])
    load_model(model)
    return model.SerializeToString(deterministic=True)
