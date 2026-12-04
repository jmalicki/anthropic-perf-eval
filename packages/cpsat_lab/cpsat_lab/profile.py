"""Paired CP-SAT presolve and root-propagation measurements."""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .domains import cardinality, compare_domains, intersection_size

if TYPE_CHECKING:
    from ortools.sat import cp_model_pb2
    from ortools.sat.python import cp_model


@dataclass
class Comparison:
    """JSON-compatible summary and, when requested, all input and reported domains."""

    report: dict
    domains: dict | None = None

    def write_details(self, path: str | Path) -> None:
        """Write a new JSON or .gz file containing the report and all requested domains."""
        if self.domains is None:
            raise ValueError("request retain_domains=True to write full details")
        path = Path(path)
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "xt", encoding="utf-8") as stream:
            json.dump({"report": self.report, "domains": self.domains}, stream, separators=(",", ":"))


def _snapshot(source) -> bytes:
    if isinstance(source, bytes):
        return source
    if isinstance(source, (str, Path)):
        return Path(source).read_bytes()
    from google.protobuf import text_format
    from ortools.sat import cp_model_pb2
    from ortools.sat.python import cp_model

    if isinstance(source, cp_model.CpModel):
        source = text_format.Parse(str(source.proto), cp_model_pb2.CpModelProto())
    if isinstance(source, cp_model_pb2.CpModelProto):
        return source.SerializeToString(deterministic=True)
    raise TypeError("expected a CpModel, CpModelProto, binary protobuf bytes, or file path")


def _profile(data: bytes, patterns, fixes, upper, stage, budget):
    import ortools
    from ortools.sat import cp_model_pb2
    from ortools.sat.python import cp_model

    proto = cp_model_pb2.CpModelProto.FromString(data)
    if proto.HasField("floating_point_objective") or proto.objective.domain:
        raise ValueError("export an explicit feasibility model preserving any objective domain first")
    proto.ClearField("objective")
    proto.ClearField("solution_hint")
    names = {}
    projected = {pattern.pattern: {} for pattern in patterns}
    for index, var in enumerate(proto.variables):
        keys = [pattern.pattern for pattern in patterns if pattern.fullmatch(var.name)]
        if keys or var.name in fixes or var.name in upper:
            if not var.name or var.name in names:
                raise ValueError(f"ambiguous projected or fixed variable name: {var.name!r}")
            names[var.name] = index
        for key in keys:
            projected[key][var.name] = index
    for key, selected in projected.items():
        if not selected:
            raise ValueError(f"empty projection {key!r}")
    bounds = [(name, value, value) for name, value in fixes.items()]
    bounds.extend((name, cp_model.INT_MIN, value) for name, value in upper.items())
    for name, lower, limit in bounds:
        if name not in names:
            raise ValueError(f"unknown probe variable {name!r}")
        row = proto.constraints.add().linear
        row.vars.append(names[name])
        row.coeffs.append(1)
        row.domain.extend([lower, limit])

    from google.protobuf import text_format

    # OR-Tools 9.15 exposes a pybind-backed model and a separate wire-format protobuf.
    model = cp_model.CpModel()
    model.proto.parse_text_format(text_format.MessageToString(proto))
    error = model.validate()
    if error:
        raise ValueError(error)
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 0
    p.keep_all_feasible_solutions_in_presolve = True
    p.fill_tightened_domains_in_response = True
    p.cp_model_probing_level = 0
    p.symmetry_level = 0
    p.max_deterministic_time = budget
    p.stop_after_presolve = stage == "presolve"
    p.stop_after_root_propagation = stage == "root"
    status = solver.status_name(solver.solve(model))
    res = solver.response_proto
    if status == "MODEL_INVALID":
        raise ValueError(res.solution_info)
    summary = {
        "sha256": hashlib.sha256(data).hexdigest(),
        "ortools_version": ortools.__version__,
        "status": status,
        "deterministic_time": res.deterministic_time,
        "budget_reached": res.deterministic_time >= budget,
        "branches": res.num_branches,
        "integer_propagations": res.num_integer_propagations,
        "lp_iterations": res.num_lp_iterations,
        "parameters": str(p),
    }
    raw = {
        pattern: {name: list(proto.variables[i].domain) for name, i in indices.items()}
        for pattern, indices in projected.items()
    }
    if status == "INFEASIBLE" or len(res.tightened_variables) != len(proto.variables):
        return summary, raw, {}
    tightened = {}
    for pattern, indices in projected.items():
        tightened[pattern] = {}
        for name, i in indices.items():
            var = res.tightened_variables[i]
            if var.name != name or not var.domain:
                raise ValueError(f"invalid returned domain for {name!r}")
            domain = list(var.domain)
            if intersection_size(raw[pattern][name], domain) != cardinality(domain):
                raise ValueError(f"reported domain escapes input domain for {name!r}")
            tightened[pattern][name] = domain
    return summary, raw, tightened


def compare_models(
    baseline: str | Path | bytes | cp_model.CpModel | cp_model_pb2.CpModelProto,
    candidate: str | Path | bytes | cp_model.CpModel | cp_model_pb2.CpModelProto,
    *,
    project: str | Sequence[str],
    fix: Mapping[str, int] | None = None,
    upper: Mapping[str, int] | None = None,
    stage: str = "presolve",
    deterministic_budget: float = 8,
    retain_domains: bool = False,
) -> Comparison:
    """Measure reported domains under matching feasibility probes, preserving both callers' models.

    Each projection is a full-match regular expression over explicit variable names.
    The caller establishes that equally named variables have the same semantic meaning.
    `fix` adds equalities and `upper` adds inclusive upper bounds in both arms.
    """
    if stage not in ("presolve", "root"):
        raise ValueError("stage must be 'presolve' or 'root'")
    if not math.isfinite(deterministic_budget) or deterministic_budget <= 0:
        raise ValueError("deterministic_budget must be finite and positive")
    patterns = [project] if isinstance(project, str) else list(project)
    if not patterns or len(patterns) != len(set(patterns)):
        raise ValueError("provide one or more distinct projection patterns")
    compiled = [re.compile(pattern) for pattern in patterns]
    fixes, upper_bounds = dict(fix or {}), dict(upper or {})
    for name, value in (*fixes.items(), *upper_bounds.items()):
        if not isinstance(name, str) or not name or type(value) is not int or not -(2**63) <= value < 2**63:
            raise ValueError("probe assignments require a named variable and a signed 64-bit integer")
    result = {
        "schema_version": 1,
        "stage": stage,
        "projections": patterns,
        "fixes": fixes,
        "upper": upper_bounds,
        "deterministic_budget_per_arm": deterministic_budget,
    }
    outputs = []
    baseline_names = {}
    details = {} if retain_domains else None
    for label, data in (("baseline", _snapshot(baseline)), ("candidate", _snapshot(candidate))):
        summary, raw, domains = _profile(data, compiled, fixes, upper_bounds, stage, deterministic_budget)
        selected_names = {key: set(group) for key, group in raw.items()}
        if label == "baseline":
            baseline_names = selected_names
        elif selected_names != baseline_names:
            raise ValueError("the two inputs select different projected variable names")
        if domains:
            summary["within_arm"] = {key: compare_domains(raw[key], domains[key]) for key in patterns}
        result[label] = summary
        outputs.append(domains)
        if details is not None:
            details[label] = {"input_domains": raw, "reported_domains": domains}
    if all(outputs):
        result["between_arms"] = {key: compare_domains(outputs[0][key], outputs[1][key]) for key in patterns}
    return Comparison(result, details)
