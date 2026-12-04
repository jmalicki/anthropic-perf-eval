"""Check whether one named variable value has a feasible completion."""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from ._model import feasibility_proto, load_model, snapshot

if TYPE_CHECKING:
    from ortools.sat import cp_model_pb2
    from ortools.sat.python import cp_model


def probe_value(
    source: str | Path | bytes | cp_model.CpModel | cp_model_pb2.CpModelProto,
    variable: str,
    value: int,
    *,
    project: str | Sequence[str] | None = None,
    fix: Mapping[str, int] | None = None,
    upper: Mapping[str, int] | None = None,
    deterministic_budget: float = 8,
) -> dict:
    """Solve a single feasibility probe and return a JSON-compatible report.

    The probe adds ``variable == value`` to the named equalities in ``fix``
    and inclusive upper bounds in ``upper``. A witness contains those named
    variables and every variable selected by the full-match ``project`` patterns.
    """
    import ortools
    from ortools.sat.python import cp_model

    if not math.isfinite(deterministic_budget) or deterministic_budget <= 0:
        raise ValueError("deterministic_budget must be finite and positive")
    if not isinstance(variable, str) or not variable:
        raise ValueError("variable must be an explicit variable name")
    fixes, upper_bounds = dict(fix or {}), dict(upper or {})
    if variable in fixes and (type(fixes[variable]) is not int or fixes[variable] != value):
        raise ValueError(f"fix conflicts with the probe value for {variable!r}")
    fixes[variable] = value
    patterns = [project] if isinstance(project, str) else list(project or ())
    if project is not None and (not patterns or len(patterns) != len(set(patterns))):
        raise ValueError("provide one or more distinct projection patterns")
    data = snapshot(source)
    proto = feasibility_proto(data, fixes, upper_bounds)
    selected = set(fixes) | set(upper_bounds)
    for pattern in patterns:
        regex = re.compile(pattern)
        matched = {var.name for var in proto.variables if regex.fullmatch(var.name)}
        if not matched:
            raise ValueError(f"empty projection {pattern!r}")
        selected.update(matched)
    indices = {}
    for index, var in enumerate(proto.variables):
        if var.name in selected:
            if not var.name or var.name in indices:
                raise ValueError(f"ambiguous witness variable name: {var.name!r}")
            indices[var.name] = index

    model = load_model(proto)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = deterministic_budget
    status = solver.solve(model)
    response = solver.response_proto
    witness = None
    if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        outcome = "feasible"
        if len(response.solution) != len(proto.variables):
            raise ValueError("solver solution does not cover the original variables")
        witness = {name: response.solution[index] for name, index in indices.items()}
    elif status == cp_model.INFEASIBLE:
        outcome = "infeasible"
    elif status == cp_model.UNKNOWN:
        outcome = "unknown"
    else:
        raise ValueError(f"{solver.status_name(status)}: {response.solution_info}")

    return {
        "schema_version": 1,
        "sha256": hashlib.sha256(data).hexdigest(),
        "ortools_version": ortools.__version__,
        "variable": variable,
        "value": value,
        "fixes": fixes,
        "upper": upper_bounds,
        "projections": patterns,
        "deterministic_budget": deterministic_budget,
        "deterministic_time": response.deterministic_time,
        "parameters": str(solver.parameters),
        "status": solver.status_name(status),
        "outcome": outcome,
        "witness": witness,
    }
