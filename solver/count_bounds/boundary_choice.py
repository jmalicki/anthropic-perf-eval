"""Select adjacent region extents, typed crossings and authenticated issue charges."""

from collections import defaultdict
from dataclasses import dataclass

from ortools.sat.python import cp_model

from problem import SLOT_LIMITS, VLEN
from .providers import Port, Work, _by_id, _check_work


ENGINES = ("alu", "valu", "load", "store", "flow")


@dataclass(frozen=True)
class RegionChoice:
    id: str
    cells: tuple[str, ...]
    inputs: tuple[Port, ...] = ()
    outputs: tuple[Port, ...] = ()


@dataclass(frozen=True)
class IssueCharge:
    id: str
    users: tuple[str, ...]
    authority: str
    together: tuple[tuple[str, ...], ...] = ()


@dataclass(frozen=True)
class IssuePath:
    id: str
    background: Work
    charges: dict[str, Work]


@dataclass(frozen=True)
class BoundaryProblem:
    tracks: tuple[tuple[str, ...], ...]
    external: tuple[Port, ...]
    demanded: tuple[Port, ...]
    choices: tuple[RegionChoice, ...]
    charges: tuple[IssueCharge, ...]
    paths: tuple[IssuePath, ...]
    exclusions: tuple[tuple[str, str], ...] = ()
    implications: tuple[tuple[str, str], ...] = ()


def _validate(problem):
    choices = _by_id(problem.choices)
    charges = _by_id(problem.charges)
    paths = _by_id(problem.paths)
    cells = {cell for track in problem.tracks for cell in track}
    if not paths or not cells or sum(map(len, problem.tracks)) != len(cells):
        raise ValueError("expected distinct cells and at least one path")
    external = set(problem.external)
    for choice in choices.values():
        if choice.cells:
            size = len(choice.cells)
            if not any(
                track[i : i + size] == choice.cells for track in problem.tracks for i in range(len(track) - size + 1)
            ):
                raise ValueError(f"{choice.id} does not span adjacent cells")
        elif not choice.outputs:
            raise ValueError(f"{choice.id} supplies neither cells nor ports")
        if (
            len(set(choice.inputs)) != len(choice.inputs)
            or len(set(choice.outputs)) != len(choice.outputs)
            or external.intersection(choice.outputs)
        ):
            raise ValueError(f"invalid typed port list for {choice.id}")
    priced = set()
    for charge in charges.values():
        participants = set(charge.users).union(*(set(term) for term in charge.together))
        if (
            not charge.authority
            or not participants
            or len(set(charge.users)) != len(charge.users)
            or any(not term or len(term) != len(set(term)) for term in charge.together)
            or participants - choices.keys()
        ):
            raise ValueError(f"unbound issue authority for {charge.id}")
        priced.update(participants)
    if priced != choices.keys():
        raise ValueError("all choices, including zero-issue edits, require declared issue authority")
    for path in paths.values():
        if path.charges.keys() != charges.keys():
            raise ValueError(f"{path.id} does not price each declared issue charge")
        _check_work(path.background)
        for cost in path.charges.values():
            _check_work(cost)
    return cells, choices, charges, paths


def _prices(cost, pooled):
    if pooled:
        return {"arith": cost.alu + VLEN * cost.valu, "load": cost.load, "store": cost.store, "flow": cost.flow}
    return {engine: getattr(cost, engine) for engine in ENGINES}


def _build(problem, *, pooled):
    cells, choices, charges, paths = _validate(problem)
    model = cp_model.CpModel()
    picked = {name: model.new_bool_var(name) for name in choices}
    for a, b in problem.exclusions:
        if a == b or a not in picked or b not in picked:
            raise ValueError("invalid choice exclusion")
        model.add_at_most_one(picked[a], picked[b])
    for a, b in problem.implications:
        if a == b or a not in picked or b not in picked:
            raise ValueError("invalid choice implication")
        model.add_implication(picked[a], picked[b])
    rank = {name: model.new_int_var(0, len(choices) - 1, f"rank:{name}") for name in choices}
    coverage, readers, suppliers = defaultdict(list), defaultdict(list), defaultdict(list)
    external = set(problem.external)
    for choice in choices.values():
        for cell in choice.cells:
            coverage[cell].append(picked[choice.id])
        for port in choice.inputs:
            readers[port].append(choice.id)
        for port in choice.outputs:
            suppliers[port].append(choice.id)
    for cell in sorted(cells):
        model.add_exactly_one(coverage[cell])

    delivered = {}
    offered = defaultdict(list)
    for port in sorted((set(problem.demanded) | readers.keys()) - external):
        active = model.new_bool_var(f"demand:{port.kind}:{port.key}")
        if port in problem.demanded:
            model.add(active == 1)
        else:
            model.add_max_equality(active, [picked[name] for name in readers[port]])
        bindings = []
        for name in suppliers[port]:
            exports = model.new_bool_var(f"export:{name}:{port.kind}:{port.key}")
            model.add_implication(exports, picked[name])
            for reader in readers[port]:
                model.add(rank[name] < rank[reader]).only_enforce_if([exports, picked[reader]])
            delivered[name, port] = exports
            offered[name].append(exports)
            bindings.append(exports)
        model.add(sum(bindings) == active)
    for choice in choices.values():
        if not choice.cells:
            model.add_bool_or(offered[choice.id]).only_enforce_if(picked[choice.id])

    charged = {name: model.new_bool_var(f"issue:{name}") for name in charges}
    for charge in charges.values():
        terms = [picked[name] for name in charge.users]
        for i, group in enumerate(charge.together):
            joined = model.new_bool_var(f"issue:{charge.id}:term:{i}")
            model.add_min_equality(joined, [picked[name] for name in group])
            terms.append(joined)
        model.add_max_equality(charged[charge.id], terms)
    capacity = _prices(Work(**{e: SLOT_LIMITS[e] for e in ENGINES}), pooled)
    burdens = {}
    for path in paths.values():
        background = _prices(path.background, pooled)
        costs = {name: _prices(cost, pooled) for name, cost in path.charges.items()}
        burdens[path.id] = {
            engine: background[engine] + sum(costs[name][engine] * charged[name] for name in charges)
            for engine in capacity
        }
    return model, picked, delivered, charged, burdens, capacity


def solve_boundary(
    problem, horizon, *, pooled=False, require=(), forbid=(), core=True, prefer_avoid=(), startup_arithmetic_limits=None
):
    """Solve resource feasibility and optionally shrink its assumption core.

    The selected regions and port bindings are common across all supplied
    paths. An infeasible core applies to this menu and the named assumptions.
    No ordering, scratch placement, or memory proof is inferred from a fit.
    """
    model, picked, delivered, charged, burdens, capacity = _build(problem, pooled=pooled)
    assumptions = {}
    for engine, cap in capacity.items():
        row = model.new_bool_var(f"capacity:{engine}")
        for per_path in burdens.values():
            model.add(per_path[engine] <= cap * horizon).only_enforce_if(row)
        assumptions[f"capacity:{engine}"] = row
    for sign, names in ((True, require), (False, forbid)):
        for name in names:
            label = f"{'require' if sign else 'forbid'}:{name}"
            assumptions[label] = picked[name] if sign else picked[name].Not()
    if startup_arithmetic_limits is not None:
        if startup_arithmetic_limits.keys() != burdens.keys() or any(
            type(limit) is not int or limit < 0 for limit in startup_arithmetic_limits.values()
        ):
            raise ValueError("startup limits must name each sampled path")
        startup = model.new_bool_var("capacity:startup-arith")
        for path, row in burdens.items():
            arithmetic = row["arith"] if pooled else row["alu"] + VLEN * row["valu"]
            model.add(arithmetic <= startup_arithmetic_limits[path]).only_enforce_if(startup)
        assumptions["capacity:startup-arith"] = startup
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1

    def check(labels):
        model.clear_assumptions()
        model.add_assumptions([assumptions[label] for label in labels])
        return solver.solve(model)

    status = check(assumptions)
    if status == cp_model.INFEASIBLE:
        answer = {"status": "INFEASIBLE"}
        if core:
            indices = set(solver.sufficient_assumptions_for_infeasibility())
            surviving = [name for name, lit in assumptions.items() if lit.index in indices]
            for name in surviving[:]:
                trial = [other for other in surviving if other != name]
                if check(trial) == cp_model.INFEASIBLE:
                    surviving = trial
            answer["assumption_core"] = surviving
        return answer
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(f"unexpected CP-SAT status {solver.status_name(status)}")

    model.minimize((1 + len(prefer_avoid)) * sum(delivered.values()) + sum(picked[name] for name in prefer_avoid))
    if check(assumptions) != cp_model.OPTIMAL:
        raise RuntimeError("could not minimize external ports for a count-feasible cover")
    active = tuple(name for name, var in picked.items() if solver.value(var))
    active_set = set(active)
    issue_names = tuple(
        charge.id
        for charge in problem.charges
        if active_set.intersection(charge.users) or any(active_set.issuperset(term) for term in charge.together)
    )
    if issue_names != tuple(name for name, var in charged.items() if solver.value(var)):
        raise ValueError("issue activation differs from the selected cover")
    totals = {}
    for path in problem.paths:
        background = _prices(path.background, pooled)
        costs = [_prices(path.charges[name], pooled) for name in issue_names]
        totals[path.id] = {engine: background[engine] + sum(row[engine] for row in costs) for engine in capacity}
        if any(
            total != solver.value(burdens[path.id][engine]) or total > horizon * capacity[engine]
            for engine, total in totals[path.id].items()
        ):
            raise ValueError("resource sum does not certify the selected cover")
    answer = {
        "status": "COUNT_FEASIBLE",
        "selected": active,
        "issue_charges": issue_names,
        "external_inputs": [
            {"value": port.key, "encoding": port.kind}
            for port in sorted(
                set(problem.external) & {p for c in problem.choices if c.id in active_set for p in c.inputs}
            )
        ],
        "external_ports": [
            {"from": name, "value": port.key, "encoding": port.kind}
            for (name, port), var in delivered.items()
            if solver.value(var)
        ],
        "issue_totals": totals,
        "minimum_slack": {
            engine: horizon * cap - max(row[engine] for row in totals.values()) for engine, cap in capacity.items()
        },
    }
    if startup_arithmetic_limits is not None:
        slack = {
            path: startup_arithmetic_limits[path] - (row["arith"] if pooled else row["alu"] + VLEN * row["valu"])
            for path, row in totals.items()
        }
        if min(slack.values()) < 0:
            raise ValueError("arithmetic sum violates the checked startup certificate")
        answer["startup_arithmetic_slack"] = min(slack.values())
    return answer


def minimum_horizon(problem, lo, hi, *, pooled=False, require=(), forbid=()):
    """Find the exact minimum issue-count horizon within the supplied interval."""

    def solve(at, *, core=False):
        return solve_boundary(problem, at, pooled=pooled, require=require, forbid=forbid, core=core)

    if solve(hi)["status"] != "COUNT_FEASIBLE":
        return {"horizon_upper": hi, **solve(hi, core=True)}
    while lo < hi:
        middle = (lo + hi) // 2
        if solve(middle)["status"] == "COUNT_FEASIBLE":
            hi = middle
        else:
            lo = middle + 1
    return {"count_floor": lo, **solve(lo)}


def minimum_extra_issues(problem, horizon, engine, *, pooled=False, require=(), forbid=(), keep_other_limits=True):
    """Minimize extra issues on one engine with named policy and capacity constraints."""
    model, picked, _, _, burdens, capacity = _build(problem, pooled=pooled)
    for name in require:
        model.add(picked[name] == 1)
    for name in forbid:
        model.add(picked[name] == 0)
    if engine not in capacity:
        raise ValueError(f"unknown resource: {engine}")
    upper = max(
        _prices(path.background, pooled)[engine] + sum(_prices(row, pooled)[engine] for row in path.charges.values())
        for path in problem.paths
    )
    slack = model.new_int_var(0, upper, "additional-issues")
    for row in burdens.values():
        model.add(row[engine] <= horizon * capacity[engine] + slack)
        if keep_other_limits:
            for other, cap in capacity.items():
                if other != engine:
                    model.add(row[other] <= horizon * cap)
    model.minimize(slack)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    status = solver.solve(model)
    if status == cp_model.INFEASIBLE:
        return None
    if status != cp_model.OPTIMAL:
        raise RuntimeError(f"unexpected issue-relief status {solver.status_name(status)}")
    return solver.value(slack)
