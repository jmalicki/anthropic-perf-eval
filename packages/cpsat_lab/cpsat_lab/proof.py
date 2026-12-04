"""Paired CP-SAT solves under a shared deterministic budget."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import TYPE_CHECKING

from ._model import load_model, snapshot, validate_budget

if TYPE_CHECKING:
    from ortools.sat import cp_model_pb2
    from ortools.sat.python import cp_model


def _prepare(data: bytes, label: str) -> tuple[cp_model.CpModel, str]:
    from google.protobuf.message import DecodeError
    from ortools.sat import cp_model_pb2

    try:
        proto = cp_model_pb2.CpModelProto.FromString(data)
        model = load_model(proto)
    except (DecodeError, ValueError) as error:
        raise ValueError(f"{label}: {error}") from error

    if proto.HasField("floating_point_objective"):
        sense = "maximize" if proto.floating_point_objective.maximize else "minimize"
    elif proto.HasField("objective"):
        sense = "maximize" if proto.objective.scaling_factor < 0 else "minimize"
    else:
        sense = "feasibility"
    return model, sense


def _solve(model: cp_model.CpModel, data: bytes, sense: str, parameters: dict, label: str) -> dict:
    from ortools.sat.python import cp_model

    solver = cp_model.CpSolver()
    for key, value in parameters.items():
        setattr(solver.parameters, key, value)

    observed_bound = None

    def record_bound(bound: float) -> None:
        nonlocal observed_bound
        if math.isfinite(bound):
            observed_bound = bound

    # The callback values may reflect the internal scaled floating-point objective.
    if model.proto.has_objective():
        objective_kind = "integer"
        solver.best_bound_callback = record_bound
    elif model.proto.has_floating_point_objective():
        objective_kind = "floating_point"
    else:
        objective_kind = "none"

    status = solver.status_name(solver.solve(model))
    response = solver.response_proto
    if status == "MODEL_INVALID":
        raise ValueError(f"{label}: {response.solution_info}")

    incumbent = bound = None
    if sense != "feasibility":
        if status in ("FEASIBLE", "OPTIMAL"):
            incumbent = response.objective_value
            bound = response.best_objective_bound
            if not math.isfinite(incumbent) or not math.isfinite(bound):
                raise ValueError(f"{label}: nonfinite objective value or bound")
        elif status == "UNKNOWN":
            # The response scalar defaults to zero when search never loaded the objective.
            bound = observed_bound
    scaling_exact = None
    if objective_kind == "floating_point" and response.has_integer_objective():
        scaling_exact = response.integer_objective.scaling_was_exact
    return {
        "sha256": hashlib.sha256(data).hexdigest(),
        "status": status,
        "objective_kind": objective_kind,
        "objective_scaling_exact": scaling_exact,
        "incumbent": incumbent,
        "best_objective_bound": bound,
        "deterministic_time": response.deterministic_time,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
        "binary_propagations": response.num_binary_propagations,
        "integer_propagations": response.num_integer_propagations,
        "lp_iterations": response.num_lp_iterations,
        "restarts": response.num_restarts,
    }


def compare_proof_effort(
    baseline: str | Path | bytes | cp_model.CpModel | cp_model_pb2.CpModelProto,
    candidate: str | Path | bytes | cp_model.CpModel | cp_model_pb2.CpModelProto,
    *,
    deterministic_budget: float = 8,
    random_seed: int = 0,
) -> dict:
    """Solve both original inputs with one worker and the same deterministic budget.

    The caller establishes that the models represent the same problem and express
    their objectives in the same units.
    """
    import ortools

    validate_budget(deterministic_budget)
    if type(random_seed) is not int or not -(2**31) <= random_seed < 2**31:
        raise ValueError("random_seed must be a signed 32-bit integer")
    budget = float(deterministic_budget)
    baseline_data, candidate_data = snapshot(baseline), snapshot(candidate)
    baseline_model, sense = _prepare(baseline_data, "baseline")
    candidate_model, candidate_sense = _prepare(candidate_data, "candidate")
    if sense != candidate_sense:
        raise ValueError("both inputs must be feasibility models or have the same objective sense")

    parameters = {
        "num_workers": 1,
        "random_seed": random_seed,
        "max_deterministic_time": budget,
        "absolute_gap_limit": 0,
        "relative_gap_limit": 0,
        "mip_compute_true_objective_bound": True,
    }
    return {
        "schema_version": 1,
        "ortools_version": ortools.__version__,
        "objective_sense": sense,
        "deterministic_budget_per_arm": budget,
        "parameters": parameters,
        "baseline": _solve(baseline_model, baseline_data, sense, parameters, "baseline"),
        "candidate": _solve(candidate_model, candidate_data, sense, parameters, "candidate"),
    }
