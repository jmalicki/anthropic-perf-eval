"""Source-checked weighted issue work and joint activation prices."""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from hashlib import sha256

from ._model import load_model, snapshot


@dataclass(frozen=True)
class ActivationImplication:
    """One signed Boolean implication proved by an original row."""

    row: int
    before: int
    after: int


@dataclass(frozen=True)
class ActivationCharge:
    """Spend equal residual work on the two ends of a proved Boolean clause."""

    amount: int
    path: tuple[ActivationImplication, ...]


@dataclass(frozen=True)
class WeightedResourceWork:
    """Lower bound on issue work, with activation costs in weighted units."""

    source_sha256: str
    capacity: int
    counted_issues: int
    omitted_conjunctions: int
    unconditional_work: int
    complementary_work: int
    charges: tuple[ActivationCharge, ...]
    residual_costs: tuple[tuple[int, int], ...]

    @property
    def joint_work(self) -> int:
        return sum(charge.amount for charge in self.charges)

    @property
    def minimum_work(self) -> int:
        return self.unconditional_work + self.complementary_work + self.joint_work


def _affine_unit(start, end):
    same_base = list(start.vars) == list(end.vars) and list(start.coeffs) == list(end.coeffs)
    return same_base and end.offset == start.offset + 1


def _weighted_issues(model, resources, selected):
    fixed = {i: v.domain[0] for i, v in enumerate(model.variables) if v.domain[0] == v.domain[-1]}
    capacity = unconditional = counted = omitted = 0
    costs = Counter()
    found = set()
    for index, weight in sorted(resources.items()):
        row = model.constraints[index]
        cumul = row.cumulative
        if (
            not row.HasField("cumulative")
            or row.enforcement_literal
            or cumul.capacity.vars
            or cumul.capacity.offset <= 0
        ):
            raise ValueError(f"row {index} must be an unconditional cumulative with positive constant capacity")
        capacity += weight * cumul.capacity.offset
        seen = set()
        for issue, demand in zip(cumul.intervals, cumul.demands, strict=True):
            if selected is not None and issue not in selected:
                continue
            source = model.constraints[issue]
            interval = source.interval
            if (
                issue in seen
                or not source.HasField("interval")
                or demand.vars
                or demand.offset != 1
                or interval.size.vars
                or interval.size.offset != 1
                or not _affine_unit(interval.start, interval.end)
            ):
                raise ValueError(f"expected unique unit-size, unit-demand interval {issue} in cumulative {index}")
            seen.add(issue)
            found.add(issue)
            guards = set(source.enforcement_literal)
            if any(~lit in guards or fixed.get(max(lit, ~lit), int(lit >= 0)) != int(lit >= 0) for lit in guards):
                continue
            guards = {lit for lit in guards if max(lit, ~lit) not in fixed}
            if len(guards) > 1:
                omitted += 1
                continue
            counted += 1
            if guards:
                costs[next(iter(guards))] += weight
            else:
                unconditional += weight
    if selected is not None and found != selected:
        raise ValueError("selected interval is not in a supplied cumulative")
    return capacity, counted, omitted, unconditional, costs


def _complementary_work(costs):
    common = 0
    residual = {}
    for var in {max(lit, ~lit) for lit in costs}:
        yes, no = costs[var], costs[~var]
        common += min(yes, no)
        if yes != no:
            residual[var if yes > no else ~var] = abs(yes - no)
    return common, residual


def _row_implications(row):
    if row.enforcement_literal:
        return ()
    kind = row.WhichOneof("constraint")
    if kind not in ("exactly_one", "bool_or"):
        return ()
    literals = getattr(row, kind).literals
    if len(literals) == 1:
        (lit,) = literals
        return ((~lit, lit),)
    if len(literals) != 2:
        return ()
    a, b = literals
    force = ((~a, b), (~b, a))
    return (*force, (a, ~b), (b, ~a)) if kind == "exactly_one" else force


def _reachable(graph, start):
    origins = {start: None}
    pending = deque([start])
    while pending:
        current = pending.popleft()
        for dest, row in graph.get(current, {}).items():
            if dest not in origins:
                origins[dest] = ActivationImplication(row, current, dest)
                pending.append(dest)
    return origins


def _discover_charges(model, residual):
    graph = {}
    for index, row in enumerate(model.constraints):
        for before, after in _row_implications(row):
            graph.setdefault(before, {}).setdefault(after, index)
    clauses = {}
    for left in sorted(residual):
        origins = _reachable(graph, ~left)
        for right in sorted(residual.keys() & origins.keys()):
            pair = tuple(sorted({left, right}))
            if pair in clauses:
                continue
            path = []
            end = right
            while end != ~left:
                edge = origins[end]
                path.append(edge)
                end = edge.before
            if path:
                clauses[pair] = tuple(reversed(path))

    remaining = residual.copy()
    charges = []
    # Forced costs first, then prefer clauses using the smallest initial
    # budget. This is a feasible packing heuristic; no optimum is assumed.
    for charged in sorted(clauses, key=lambda pair: (len(pair), min(residual[i] for i in pair), pair)):
        weight = min(remaining[i] for i in charged)
        if weight:
            charges.append(ActivationCharge(weight, clauses[charged]))
            for i in charged:
                remaining[i] -= weight
    return tuple(charges)


def _verify_charges(model, residual, charges):
    remaining = residual.copy()
    for charge in charges:
        if (
            not isinstance(charge, ActivationCharge)
            or type(charge.amount) is not int
            or charge.amount <= 0
            or not charge.path
        ):
            raise ValueError("activation charges require a positive integer amount and a nonempty source path")
        for i, step in enumerate(charge.path):
            if (
                not isinstance(step, ActivationImplication)
                or type(step.row) is not int
                or not 0 <= step.row < len(model.constraints)
                or type(step.before) is not int
                or type(step.after) is not int
                or (step.before, step.after) not in _row_implications(model.constraints[step.row])
                or (i and charge.path[i - 1].after != step.before)
            ):
                raise ValueError("activation clause has an unsupported source implication")
        ends = {~charge.path[0].before, charge.path[-1].after}
        if any(remaining.get(lit, 0) < charge.amount for lit in ends):
            raise ValueError("activation charge exceeds the remaining literal cost")
        for lit in ends:
            remaining[lit] -= charge.amount
    return tuple(sorted((lit, cost) for lit, cost in remaining.items() if cost))


def weighted_resource_work(
    source,
    *,
    resources: Mapping[int, int],
    intervals: Iterable[int] | None = None,
    charges: Iterable[ActivationCharge] | None = None,
) -> WeightedResourceWork:
    """Count and price unit issues in caller-selected weighted cumulative rows.

    A job with a fixed-true or absent presence guard contributes unconditional
    work. Complementary single-literal costs pay their shared minimum once.
    Remaining positive costs fund clauses implied by original, unguarded
    binary exactly-one and OR rows. Multi-literal presence guards are omitted.
    Passing explicit charges replays those paths and checks the used budgets.

    This function certifies work, not its temporal containment. If intervals
    are restricted to a calendar, the caller must establish that they execute
    inside it when present before dividing by the weighted tick capacity.
    """
    from ortools.sat import cp_model_pb2

    data = snapshot(source)
    model = cp_model_pb2.CpModelProto.FromString(data)
    load_model(model)
    if not resources or any(
        type(row) is not int or not 0 <= row < len(model.constraints) or type(weight) is not int or weight <= 0
        for row, weight in resources.items()
    ):
        raise ValueError("resources must map original row indices to positive integer weights")
    selected = None
    if intervals is not None:
        selected = set()
        for i in intervals:
            if type(i) is not int or not 0 <= i < len(model.constraints):
                raise ValueError("intervals must contain original row indices")
            selected.add(i)
    capacity, counted, omitted, unconditional, costs = _weighted_issues(model, resources, selected)
    complementary, residual = _complementary_work(costs)
    proof = _discover_charges(model, residual) if charges is None else tuple(charges)
    remaining = _verify_charges(model, residual, proof)
    return WeightedResourceWork(
        sha256(data).hexdigest(), capacity, counted, omitted, unconditional, complementary, proof, remaining
    )
