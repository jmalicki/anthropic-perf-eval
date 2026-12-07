"""Explicit Boolean LP relaxations with independently checked rational certificates."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha256

from ._model import load_model, snapshot, validate_budget

MIN, MAX = -(2**63), 2**63 - 1


@dataclass(frozen=True)
class BooleanLpRow:
    """One normalized inequality, in original variable and constraint order."""

    coefficients: tuple[tuple[int, int], ...]
    upper: int
    source_index: int | None


@dataclass(frozen=True)
class BooleanLp:
    """An immutable static LP, in the displayed objective's units."""

    source_sha256: str
    bounds: tuple[tuple[int, int], ...]
    rows: tuple[BooleanLpRow, ...]
    objective: tuple[tuple[int, int], ...]
    offset: int
    maximize: bool


def _combine(terms):
    combined = Counter()
    for variable, coefficient in terms:
        combined[variable] += coefficient
    return tuple((variable, coefficient) for variable, coefficient in sorted(combined.items()) if coefficient)


def _literal(ref):
    return (ref, 1, 0) if ref >= 0 else (~ref, -1, 1)


def _box_upper(terms, bounds):
    return sum(coefficient * bounds[variable][int(coefficient > 0)] for variable, coefficient in terms)


def build_boolean_lp(source) -> BooleanLp:
    """Build the documented clause, exactly-one, and box big-M relaxation."""
    from ortools.sat import cp_model_pb2

    data = snapshot(source)
    model = cp_model_pb2.CpModelProto.FromString(data)
    load_model(model)
    bounds = tuple(tuple(v.domain) for v in model.variables)
    if any(bound not in ((0, 1), (0, 0), (1, 1)) for bound in bounds):
        raise ValueError("the Boolean LP requires canonical Boolean or fixed Boolean domains")
    objective = model.objective
    if (
        not model.HasField("objective")
        or model.HasField("floating_point_objective")
        or objective.domain
        or objective.scaling_factor not in (-1, 1)
        or not objective.offset.is_integer()
        or objective.integer_before_offset
        or objective.integer_after_offset
        or objective.integer_scaling_factor
    ):
        raise ValueError("expected an integer objective with unit scaling, integral offset, and no objective domain")
    if any(not 0 <= i < len(bounds) for i in objective.vars):
        raise ValueError("unsupported integer objective variable reference")
    sign = int(objective.scaling_factor)
    rows = []

    def add(terms, limit, source_index, guard=None):
        terms = _combine(terms)
        if any(not 0 <= i < len(bounds) for i, _ in terms):
            raise ValueError(f"unsupported LP row variable reference at source {source_index}")
        if guard is not None:
            variable, sign, constant = _literal(guard)
            big_m = max(0, _box_upper(terms, bounds) - limit)
            terms = _combine((*terms, (variable, sign * big_m)))
            limit += (1 - constant) * big_m
        rows.append(BooleanLpRow(terms, limit, source_index))

    for index, row in enumerate(model.constraints):
        kind = row.WhichOneof("constraint")
        guards = row.enforcement_literal
        if kind == "linear" and len(guards) <= 1 and len(row.linear.domain) == 2:
            lo, hi = row.linear.domain
            terms = tuple(zip(row.linear.vars, row.linear.coeffs, strict=True))
            guard = guards[0] if guards else None
            if hi != MAX:
                add(terms, hi, index, guard)
            if lo != MIN:
                add(((i, -a) for i, a in terms), -lo, index, guard)
        elif not guards and kind in ("bool_or", "bool_and", "exactly_one"):
            literals = [_literal(ref) for ref in getattr(row, kind).literals]
            groups = [[literal] for literal in literals] if kind == "bool_and" else [literals]
            for group in groups:
                terms = [(i, coefficient) for i, coefficient, _ in group]
                constant = sum(offset for _, _, offset in group)
                add(((i, -a) for i, a in terms), constant - 1, index)
                if kind == "exactly_one":
                    add(terms, 1 - constant, index)
        else:
            raise ValueError(f"unsupported Boolean LP constraint {index}: {kind}")
    for assumption in model.assumptions:
        variable, slope, constant = _literal(assumption)
        add([(variable, -slope)], constant - 1, None)
    return BooleanLp(
        sha256(data).hexdigest(),
        bounds,
        tuple(rows),
        _combine((i, sign * a) for i, a in zip(objective.vars, objective.coeffs, strict=True)),
        sign * int(objective.offset),
        sign < 0,
    )


def _rational(values):
    if any(type(x) not in (int, str, Fraction) for x in values):
        raise ValueError("certificates must use integer or rational-string values")
    return tuple(Fraction(x) for x in values)


def check_boolean_lp_point(lp: BooleanLp, values) -> Fraction:
    """Check a complete point exactly and return its exact objective value."""
    values = _rational(tuple(values))
    for value, (lo, hi) in zip(values, lp.bounds, strict=True):
        if not lo <= value <= hi:
            raise ValueError("point violates a variable bound")
    for index, row in enumerate(lp.rows):
        if sum(a * values[i] for i, a in row.coefficients) > row.upper:
            raise ValueError(f"point violates LP row {index} (source {row.source_index})")
    return lp.offset + sum(a * values[i] for i, a in lp.objective)


@dataclass(frozen=True)
class BooleanLpBoundProof:
    """Exact support for one upper (max) or lower (min) bound on this source."""

    source_sha256: str
    bound: Fraction
    row_weights: tuple[tuple[int, Fraction], ...]
    source_constraints: tuple[int, ...]
    box_weights: tuple[tuple[int, Fraction], ...]


def explain_boolean_lp_bound(lp: BooleanLp, multipliers) -> BooleanLpBoundProof:
    """Expose the rows and variable bounds used by a checked dual certificate.

    Row indices address lp.rows, including any assumption rows. A positive box
    weight uses the variable upper bound, a negative weight the lower bound.
    Weights apply to the objective after it is oriented toward maximization.
    """
    multipliers = _rational(tuple(multipliers))
    sense = 1 if lp.maximize else -1
    residual = {i: Fraction(sense * a) for i, a in lp.objective}
    bound = Fraction(sense * lp.offset)
    weights = []
    sources = set()
    for index, (weight, row) in enumerate(zip(multipliers, lp.rows, strict=True)):
        if weight < 0:
            raise ValueError("dual certificate has a negative multiplier")
        if not weight:
            continue
        weights.append((index, weight))
        if row.source_index is not None:
            sources.add(row.source_index)
        bound += weight * row.upper
        for i, a in row.coefficients:
            residual[i] = residual.get(i, 0) - weight * a
    box_weights = tuple(sorted((i, weight) for i, weight in residual.items() if weight))
    bound += _box_upper(box_weights, lp.bounds)
    return BooleanLpBoundProof(lp.source_sha256, sense * bound, tuple(weights), tuple(sorted(sources)), box_weights)


def check_boolean_lp_bound(lp: BooleanLp, multipliers) -> Fraction:
    """Check a box-residual dual certificate and return an exact directional bound."""
    return explain_boolean_lp_bound(lp, multipliers).bound


def diagnose_boolean_lp(
    source, *, deterministic_budget: float = 4, iteration_limit: int = 20_000, max_denominator: int = 100_000
) -> dict:
    """Solve with GLOP, reporting only quantities supported by exact replay."""
    import ortools
    from ortools.linear_solver import pywraplp

    validate_budget(deterministic_budget)
    if type(iteration_limit) is not int or not 0 < iteration_limit <= MAX:
        raise ValueError("iteration_limit must be a positive signed 64-bit integer")
    if type(max_denominator) is not int or max_denominator < 1:
        raise ValueError("max_denominator must be a positive integer")
    lp = build_boolean_lp(source)
    solver = pywraplp.Solver.CreateSolver("GLOP")
    if solver is None:
        raise RuntimeError("GLOP is unavailable")
    parameters = (
        f"max_number_of_iterations: {iteration_limit}\nmax_deterministic_time: {float(deterministic_budget):.17g}\n"
        "random_seed: 0\nnum_omp_threads: 1\n"
    )
    if not solver.SetSolverSpecificParametersAsString(parameters):
        raise ValueError("GLOP rejected the deterministic limits")
    variables = [solver.NumVar(lo, hi, "") for lo, hi in lp.bounds]
    constraints = []
    for source_row in lp.rows:
        row = solver.RowConstraint(-solver.infinity(), source_row.upper, "")
        for index, coefficient in source_row.coefficients:
            row.SetCoefficient(variables[index], coefficient)
        constraints.append(row)
    g = solver.Objective()
    sense = 1 if lp.maximize else -1
    for i, a in lp.objective:
        g.SetCoefficient(variables[i], sense * a)
    g.SetMaximization()
    status = solver.Solve()
    labels = {
        pywraplp.Solver.OPTIMAL: "OPTIMAL",
        pywraplp.Solver.FEASIBLE: "FEASIBLE",
        pywraplp.Solver.INFEASIBLE: "INFEASIBLE",
        pywraplp.Solver.UNBOUNDED: "UNBOUNDED",
        pywraplp.Solver.ABNORMAL: "ABNORMAL",
        pywraplp.Solver.MODEL_INVALID: "MODEL_INVALID",
        pywraplp.Solver.NOT_SOLVED: "NOT_SOLVED",
    }
    point = value = multipliers = bound = None
    rejection = None
    if status in (pywraplp.Solver.FEASIBLE, pywraplp.Solver.OPTIMAL):
        try:
            point = [str(Fraction(v.solution_value()).limit_denominator(max_denominator)) for v in variables]
            value = str(check_boolean_lp_point(lp, point))
        except (ValueError, OverflowError) as error:
            rejection = str(error)
            point = None
        estimates = [row.dual_value() for row in constraints]
        multipliers = [
            str(Fraction(max(0, estimate)).limit_denominator(max_denominator)) if math.isfinite(estimate) else "0"
            for estimate in estimates
        ]
        bound = str(check_boolean_lp_bound(lp, multipliers))
    return {
        "schema_version": 1,
        "source_sha256": lp.source_sha256,
        "ortools_version": ortools.__version__,
        "solver_status": labels.get(status, "UNKNOWN"),
        "iterations": solver.iterations(),
        "iteration_limit": iteration_limit,
        "deterministic_budget": deterministic_budget,
        "max_denominator": max_denominator,
        "parameters": parameters,
        "variables": len(variables),
        "rows": len(constraints),
        "objective_sense": "maximize" if lp.maximize else "minimize",
        "exact_point_objective": value,
        "exact_directional_bound": bound,
        "point": point,
        "bound_multipliers": multipliers,
        "point_rejection": rejection,
    }
