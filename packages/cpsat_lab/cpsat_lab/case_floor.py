"""Prove one end-clock floor across programs selected by an exactly-one row."""

from graphlib import TopologicalSorter
from hashlib import sha256

from ._model import load_model, snapshot
from .choice_windows import _arcs
from .issue_bounds import issue_windows
from .resource_lags import _resource


def _arm(model, end, resources, arcs, literal, facts):
    fixed = {lit if lit >= 0 else ~lit: int(lit >= 0) for lit in facts}
    active = set().union(*(edges for guard, edges in arcs.items() if guard <= facts))
    finishes = {u for u, v, lag in active if v == end and lag >= 1 and u != end}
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
    dependencies = {clock: {} for clock in jobs}
    for before, after, lag in sorted(active):
        if lag >= 0 and before in jobs and after in jobs and before != after:
            pred = dependencies[after]
            pred[before] = max(pred.get(before, 0), lag)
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


def case_issue_floor(source, *, end, exactly_one, cumulatives):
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
    if type(exactly_one) is not int or not 0 <= exactly_one < len(model.constraints):
        raise ValueError("invalid exactly-one row")
    row = model.constraints[exactly_one]
    if row.enforcement_literal or not row.HasField("exactly_one") or not row.exactly_one.literals:
        raise ValueError("expected a nonempty unconditional exactly-one row")
    literals = list(row.exactly_one.literals)
    if len({lit if lit >= 0 else ~lit for lit in literals}) != len(literals):
        raise ValueError("choice arms must use distinct Boolean variables")
    arcs = _arcs(model)
    arms = []
    for selected in literals:
        facts = {lit if lit == selected else ~lit for lit in literals}
        arms.append(_arm(model, end, resources, arcs, selected, facts))
    return {
        "source_sha256": sha256(data).hexdigest(),
        "end": end,
        "exactly_one": exactly_one,
        "cumulatives": resources,
        "arms": arms,
        "floor": min(a["floor"] for a in arms),
    }


def apply_case_issue_floor(source, certificate):
    """Replay the source derivation, then return binary proto with one added row."""
    from ortools.sat import cp_model_pb2

    data = snapshot(source)
    verified = case_issue_floor(
        data, end=certificate["end"], exactly_one=certificate["exactly_one"], cumulatives=certificate["cumulatives"]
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
