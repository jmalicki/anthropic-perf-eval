"""Count relaxation for typed, possibly multi-output compiler providers."""

from collections import defaultdict
from dataclasses import dataclass
import math


@dataclass(frozen=True, order=True)
class Port:
    key: str
    kind: str


@dataclass(frozen=True)
class Work:
    alu: int = 0
    valu: int = 0
    load: int = 0
    store: int = 0
    flow: int = 0

    def resources(self):
        return self.alu + 8 * self.valu, self.load, self.store, self.flow


@dataclass(frozen=True)
class Setup:
    id: str
    work: Work


@dataclass(frozen=True)
class Provider:
    id: str
    inputs: tuple[Port, ...]
    outputs: tuple[Port, ...]
    work: Work
    setup: tuple[str, ...] = ()


@dataclass(frozen=True)
class Problem:
    inputs: tuple[Port, ...]
    demanded: tuple[Port, ...]
    providers: tuple[Provider, ...]
    baseline: tuple[str, ...]
    setups: tuple[Setup, ...] = ()
    background: Work = Work()


@dataclass(frozen=True)
class SelectionBound:
    """A linear limit on adapter-supplied units, optionally guarded by selected providers."""

    id: str
    weights: tuple[tuple[str, int], ...]
    minimum: int = 0
    maximum: int | None = None
    excluded: tuple[int, ...] = ()
    when: tuple[str, ...] = ()


@dataclass(frozen=True)
class SelectionCost:
    """One row of an optional ranking score: ceil((background + weights) / divisor)."""

    id: str
    weights: tuple[tuple[str, int], ...]
    background: int = 0
    divisor: int = 1


@dataclass(frozen=True)
class SetupCharge:
    id: str
    work: Work
    # None means this setup executes on the scenario whenever emitted.
    # Otherwise only these providers invoke it on the scenario.
    users: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Scenario:
    id: str
    providers: tuple[tuple[str, Work], ...]
    setups: tuple[SetupCharge, ...] = ()
    background: Work = Work()
    requires: tuple[str, ...] = ()
    excludes: tuple[str, ...] = ()


@dataclass(frozen=True)
class PathEnvelope:
    """Adapter-certified reachable paths (possibly an incomplete subset)."""

    scenarios: tuple[Scenario, ...]
    complete: bool
    unresolved: tuple[str, ...] = ()


def _ports(values):
    result = set(values)
    if len(result) != len(values) or any(not isinstance(p, Port) or not p.key or not p.kind for p in result):
        raise ValueError("invalid or duplicate typed port")
    return result


def _by_id(definitions):
    result = {d.id: d for d in definitions}
    if len(result) != len(definitions) or any(not i for i in result):
        raise ValueError("invalid or duplicate definition ID")
    return result


def validate_cover(problem, cover):
    """Verify exact coverage, relevance, and an executable dependency order."""
    definitions = _by_id(problem.providers)
    if len(set(cover)) != len(cover) or any(i not in definitions for i in cover):
        raise ValueError("unknown or duplicate selected provider")
    declared = set(problem.inputs)
    pending = [definitions[i] for i in cover]
    demanded = set(problem.demanded)
    declared_outputs = set()
    used = demanded.union(*(set(p.inputs) for p in pending))
    for p in pending:
        if declared_outputs.intersection(p.outputs) or declared.intersection(p.outputs):
            raise ValueError("multiple selected definitions")
        if not used.intersection(p.outputs):
            raise ValueError("selected provider has no demand")
        declared_outputs.update(p.outputs)
    if not used <= declared | declared_outputs:
        raise ValueError("missing required typed port")
    while pending:
        ready = [p for p in pending if declared.issuperset(p.inputs)]
        if not ready:
            raise ValueError("selected providers contain a dependency cycle")
        for p in ready:
            declared.update(p.outputs)
        ready_ids = {p.id for p in ready}
        pending = [p for p in pending if p.id not in ready_ids]


def _check_work(work):
    if any(type(n) is not int or n < 0 for n in (work.alu, work.valu, work.load, work.store, work.flow)):
        raise ValueError("resource counts must be nonnegative integers")


def _validate(problem):
    inputs = _ports(problem.inputs)
    demanded = _ports(problem.demanded)
    setups = _by_id(problem.setups)
    _by_id(problem.providers)
    outputs = set()
    for p in problem.providers:
        _ports(p.inputs)
        produced = _ports(p.outputs)
        if not produced or produced & inputs:
            raise ValueError("each provider must define a non-input port")
        if len(set(p.setup)) != len(p.setup) or set(p.setup) - setups.keys():
            raise ValueError("invalid shared setup reference")
        outputs.update(produced)
    for work in (problem.background, *(p.work for p in problem.providers), *(s.work for s in problem.setups)):
        _check_work(work)
    validate_cover(problem, problem.baseline)
    return inputs, demanded, outputs


def _path_rows(model, problem, paths, selected, setup_on):
    """Translate caller-certified correlated work into conditional issue rows."""
    if paths.complete and (paths.unresolved or not paths.scenarios) or not paths.complete and not paths.unresolved:
        raise ValueError("path envelope must state whether coverage is complete and why it is unresolved")
    _by_id(paths.scenarios)
    setup_users = {setup.id: {p.id for p in problem.providers if setup.id in p.setup} for setup in problem.setups}
    rows = []
    for scenario in paths.scenarios:
        work = dict(scenario.providers)
        require, exclude = set(scenario.requires), set(scenario.excludes)
        if (require | exclude | work.keys()) - selected.keys() or require & exclude:
            raise ValueError("invalid provider reference or inconsistent path guard")
        if len(work) != len(scenario.providers):
            raise ValueError("duplicate provider charge on one path")
        charges = []
        for name, cost in work.items():
            _check_work(cost)
            charges.append((selected[name], cost.resources()))
        for name, setup in _by_id(scenario.setups).items():
            _check_work(setup.work)
            if name not in setup_users or (
                setup.users is not None and (not setup.users or set(setup.users) - setup_users[name])
            ):
                raise ValueError("invalid path setup or user")
            if setup.users is None:
                active = setup_on[name]
            else:
                active = model.NewBoolVar(f"{scenario.id}/setup/{name}")
                model.AddMaxEquality(active, [selected[p] for p in setup.users])
            charges.append((active, setup.work.resources()))
        conditions = [selected[p] for p in sorted(require)] + [selected[p].Not() for p in sorted(exclude)]
        present = None
        if conditions:
            present = model.NewBoolVar(f"path/{scenario.id}")
            model.AddBoolAnd(conditions).OnlyEnforceIf(present)
            model.AddBoolOr([item.Not() for item in conditions]).OnlyEnforceIf(present.Not())
        _check_work(scenario.background)
        rows.append((scenario.background.resources(), charges, present))
    return rows


def _selection_weights(row, selected):
    weights = dict(row.weights)
    if (
        len(weights) != len(row.weights)
        or weights.keys() - selected.keys()
        or any(type(n) is not int or n < 0 for n in weights.values())
    ):
        raise ValueError(f"invalid weights for {row.id!r}")
    return weights


def solve(
    problem,
    *,
    tie_limit=8,
    deterministic_time=1.0,
    paths=None,
    selection_bounds=(),
    selection_costs=(),
    cost_first=False,
):
    """Minimize a pooled issue-count lower bound, preserving equivalence ties.

    A finite tie limit or solve timeout can leave a frontier unresolved. The
    verified semantic baseline is always returned separately. A cover is not
    a schedule or a proof of the registered materializer's semantics.
    Optional selection bounds restrict this solve's proposal domain. The
    adapter is responsible for the units and for any interpretation of the
    returned count bound beyond that domain. Optional costs rank the
    maximum normalized selection charge lexicographically with the issue
    count. A score changes proposal order, and carries no pruning certificate.
    """
    from ortools.sat.python import cp_model
    from problem import SLOT_LIMITS

    if type(tie_limit) is not int or tie_limit < 1:
        raise ValueError("tie_limit must be a positive integer")
    if not math.isfinite(deterministic_time) or deterministic_time < 0:
        raise ValueError("deterministic_time must be finite and nonnegative")
    inputs, demanded, outputs = _validate(problem)
    model = cp_model.CpModel()
    selected = {p.id: model.NewBoolVar(p.id) for p in problem.providers}
    setup_on = {s.id: model.NewBoolVar(s.id) for s in problem.setups}
    rank = {port: model.NewIntVar(0, len(outputs), port.key) for port in outputs}
    producers, readers, setup_users = defaultdict(list), defaultdict(list), defaultdict(list)
    for p in problem.providers:
        for port in p.outputs:
            producers[port].append(selected[p.id])
        for port in p.inputs:
            readers[port].append(selected[p.id])
        for name in p.setup:
            setup_users[name].append(selected[p.id])
    for port in sorted(outputs):
        amount = sum(producers[port])
        model.Add(amount <= 1)
        if port in demanded:
            model.Add(amount == 1)
        for reader in readers[port]:
            model.Add(amount >= reader)
    for p in problem.providers:
        active = selected[p.id]
        if not set(p.inputs) <= inputs | outputs:
            model.Add(active == 0)
            continue
        for output in p.outputs:
            for source in p.inputs:
                if source not in inputs:
                    model.Add(rank[output] >= rank[source] + 1).OnlyEnforceIf(active)
        if not demanded.intersection(p.outputs):
            model.AddBoolOr([q for port in p.outputs for q in readers[port]]).OnlyEnforceIf(active)
    for name, active in setup_on.items():
        users = setup_users[name]
        if users:
            model.AddMaxEquality(active, users)
        else:
            model.Add(active == 0)

    for limit in _by_id(selection_bounds).values():
        weights = _selection_weights(limit, selected)
        if (
            type(limit.minimum) is not int
            or limit.minimum < 0
            or limit.maximum is not None
            and (type(limit.maximum) is not int or limit.maximum < limit.minimum)
            or any(type(n) is not int or n < 0 for n in limit.excluded)
        ):
            raise ValueError(f"invalid selection bound {limit.id!r}")
        if len(set(limit.when)) != len(limit.when) or set(limit.when) - selected.keys():
            raise ValueError(f"invalid selection guard {limit.id!r}")
        guards = [selected[name] for name in limit.when]
        demand = sum(n * selected[name] for name, n in weights.items())
        if limit.minimum:
            model.Add(demand >= limit.minimum).OnlyEnforceIf(guards)
        if limit.maximum is not None:
            model.Add(demand <= limit.maximum).OnlyEnforceIf(guards)
        for amount in limit.excluded:
            model.Add(demand != amount).OnlyEnforceIf(guards)

    capacity = (
        8 * SLOT_LIMITS["valu"] + SLOT_LIMITS["alu"],
        SLOT_LIMITS["load"],
        SLOT_LIMITS["store"],
        SLOT_LIMITS["flow"],
    )
    if paths is None:
        work = [(selected[p.id], p.work.resources()) for p in problem.providers]
        work.extend((setup_on[s.id], s.work.resources()) for s in problem.setups)
        rows = [(problem.background.resources(), work, None)]
    else:
        rows = _path_rows(model, problem, paths, selected, setup_on)
    limit = max(
        (
            (base + sum(row[i] for _, row in work) + slots - 1) // slots
            for background, work, _ in rows
            for i, (base, slots) in enumerate(zip(background, capacity))
        ),
        default=0,
    )
    bound = model.NewIntVar(0, limit, "cycles")
    for background, work, present in rows:
        for i, (base, slots) in enumerate(zip(background, capacity)):
            constraint = model.Add(base + sum(row[i] * on for on, row in work) <= slots * bound)
            if present is not None:
                constraint.OnlyEnforceIf(present)
    objective = bound
    if selection_costs:
        costs = []
        for row in _by_id(selection_costs).values():
            weights = _selection_weights(row, selected)
            if type(row.background) is not int or row.background < 0 or type(row.divisor) is not int or row.divisor < 1:
                raise ValueError(f"invalid selection cost {row.id!r}")
            costs.append((row, weights))
        top = max((row.background + sum(weights.values()) + row.divisor - 1) // row.divisor for row, weights in costs)
        score = model.NewIntVar(0, top, "selection_rank")
        for row, weights in costs:
            model.Add(row.background + sum(n * selected[name] for name, n in weights.items()) <= row.divisor * score)
        objective = score * (limit + 1) + bound if cost_first else bound * (top + 1) + score
    model.Minimize(objective)

    result = {
        "status": "UNKNOWN",
        "objective": None,
        "objective_lower": None,
        "covers": [],
        "ties_complete": False,
        "tie_status": "UNRESOLVED",
        "baseline": problem.baseline,
        "higher_count_covers_unresolved": True,
        "deterministic_time": 0.0,
    }
    if paths is not None:
        result.update(
            path_coverage_complete=paths.complete,
            unresolved_paths=paths.unresolved,
            modeled_paths=tuple(s.id for s in paths.scenarios),
            cover_paths=[],
        )
        if not rows:
            return result

    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = deterministic_time
    if paths is not None and paths.complete and all(present is not None for _, _, present in rows):
        # Audit reachability guard coverage without changing feasible
        # choices in the original model. A missing case is an adapter
        # error, not a reason to remove the otherwise legal cover.
        audit = model.Clone()
        audit.ClearObjective()
        audit.AddBoolAnd([present.Not() for _, _, present in rows])
        coverage_status = solver.Solve(audit)
        result["deterministic_time"] += solver.response_proto.deterministic_time
        if coverage_status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            raise ValueError("complete path envelope leaves a provider cover without a scenario")
        if coverage_status != cp_model.INFEASIBLE:
            result.update(
                path_coverage_complete=False, unresolved_paths=("compile-time path-guard coverage is unresolved",)
            )
    status = solver.Solve(model)
    result["deterministic_time"] += solver.response_proto.deterministic_time
    result["status"] = solver.StatusName(status)
    model_proto = model.Proto()
    result["model_sizes"] = {
        "variables": len(model_proto.variables),
        "constraints": len(model_proto.constraints),
        "intervals": sum(ct.has_interval() for ct in model_proto.constraints),
    }
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return result

    def record():
        cover = tuple(i for i, active in selected.items() if solver.Value(active))
        validate_cover(problem, cover)
        active_ids = set(cover)
        for limit in selection_bounds:
            if not set(limit.when) <= active_ids:
                continue
            demand = sum(n for name, n in limit.weights if name in active_ids)
            if (
                demand < limit.minimum
                or limit.maximum is not None
                and demand > limit.maximum
                or demand in limit.excluded
            ):
                raise AssertionError(f"returned cover violates {limit.id!r}")
        result["covers"].append(cover)
        if paths is not None:
            result["cover_paths"].append(
                tuple(
                    scenario.id
                    for scenario, (_, _, present) in zip(paths.scenarios, rows)
                    if present is None or solver.Value(present)
                )
            )
        model.AddBoolOr([active.Not() if i in cover else active for i, active in selected.items()])

    best = solver.Value(objective)
    if selection_costs:
        result.update(
            selection_score=solver.Value(score),
            rank_objective=best,
            rank_objective_lower=solver.BestObjectiveBound(),
            cost_first=cost_first,
        )
    count_lower = solver.BestObjectiveBound()
    if selection_costs:
        count_lower = None if cost_first else math.floor(count_lower / (top + 1))
    result.update(objective=solver.Value(bound), objective_lower=count_lower)
    record()
    if status != cp_model.OPTIMAL:
        return result
    model.Add(objective == best)
    model.ClearObjective()
    result["tie_status"] = "LIMIT"
    while len(result["covers"]) < tie_limit:
        status = solver.Solve(model)
        result["deterministic_time"] += solver.response_proto.deterministic_time
        if status == cp_model.INFEASIBLE:
            result.update(ties_complete=True, tie_status="EXHAUSTED")
            break
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            result["tie_status"] = solver.StatusName(status)
            break
        record()
    return result
