#!/usr/bin/env python3
"""Prove dominance bounds for joint four-tick compulsory engine service."""

import argparse
from collections import Counter
from dataclasses import replace
import hashlib
import importlib.util
import json
import math
import sys
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "docs/research/native-proof-strength"))
sys.path.insert(0, str(ROOT))
from choice_lags import add_choice_lags, consumer_disjunctions  # noqa: E402
from endpoint import WEIGHT, objective_cap, read_model, require, resource_issues, tighten
from drain import drain_bound  # noqa: E402
from prefix import project, task_list  # noqa: E402
from prefix_idle import calendar, check_assignment
from optimizer import interior_optional_work  # noqa: E402
from startup_choices import encoding_rows  # noqa: E402
from scripts.research.solver_budget import budget_stop  # noqa: E402

SHA = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"


def build(raw, threshold):
    require(hashlib.sha256(raw).hexdigest() == SHA, "unexpected native source")
    p = cp_model_pb2.CpModelProto.FromString(raw)
    booleans = {i for i, v in enumerate(p.variables) if list(v.domain) == [0, 1]}
    lag_counts = add_choice_lags(p, booleans)
    objective_cap(p, 882)
    _, _, bounds, ordinary, guarded, _ = tighten(p)
    tasks = task_list(p)
    symbols = {}
    model = project(p, bounds, ordinary, guarded, tasks, 4, {1: 8, 2: 40, 3: 74}, artifacts=symbols)
    encoding = encoding_rows(p, model, symbols["guards"])
    charge = Counter()
    for engine, _, literal in tasks:
        if literal is not None:
            charge[literal] += WEIGHT.get(engine, 0)
    terms = {"cumul_alu": [], "cumul_valu": []}
    for (index, _), issue in symbols["issues"].items():
        engine, _, literal = tasks[index]
        if engine in terms and (literal is None or charge[literal] == charge[~literal]):
            terms[engine].append(issue)
    alu = sum(terms["cumul_alu"])
    valu = sum(terms["cumul_valu"])
    model.add(alu + 8 * valu <= 134)
    model.add(valu >= threshold)
    model.maximize(alu)
    return model, (p, bounds, ordinary, guarded, tasks), symbols, terms, encoding, lag_counts


def run(raw, threshold, budget):
    model, source, symbols, terms, encoding, lags = build(raw, threshold)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.linearization_level = 2
    solver.parameters.max_deterministic_time = budget
    solver.parameters.max_time_in_seconds = 300
    status = solver.solve(model)
    name = solver.status_name(status)
    r = solver.response_proto
    if name == "MODEL_INVALID":
        raise ValueError(r.solution_info)
    upper, witness = 48, None  # full four-tick ALU capacity is always a valid fallback
    if name in ("FEASIBLE", "OPTIMAL"):
        upper = min(48, math.ceil(r.best_objective_bound))
        vals = list(r.solution)
        check_assignment(model, vals)
        counts = {k: sum(vals[v.index] for v in vs) for k, vs in terms.items()}
        require(
            counts["cumul_valu"] >= threshold and counts["cumul_alu"] == round(solver.objective_value), "bad witness"
        )
        engines, lanes = calendar(source, symbols, 4, vals)
        witness = {
            "alu": counts["cumul_alu"],
            "valu": counts["cumul_valu"],
            "engine_counts": engines,
            "core_lanes": lanes,
            "assignment_hex": bytes(vals).hex(),
        }
    elif name == "INFEASIBLE":
        upper = None
    return dict(
        threshold=threshold,
        status=name,
        upper=upper,
        witnessed=witness,
        budget=budget,
        deterministic_time=r.deterministic_time,
        stop=budget_stop(name, r.deterministic_time, budget, r.wall_time, 300),
        branches=r.num_branches,
        conflicts=r.num_conflicts,
        encoding_rows=encoding,
        lag_counts=lags,
        variables=len(model.proto.variables),
        constraints=len(model.proto.constraints),
    )


def feasible_pairs(frontier, k):
    # Missing thresholds fall back to the physical four-tick ALU capacity.
    by = {row["threshold"]: row["upper"] for row in frontier}
    out = []
    for s in range((7261 + 48 + 24) // 8 + 1):
        witness = None
        for v in range(17):  # A4 + 8*V4 <= 134 implies V4 <= 16
            available = [u for t, u in by.items() if t <= v]
            if any(u is None for u in available):
                continue
            amax = min([48, *(u for u in available if u is not None), 134 - 8 * v])
            for dv in range(9):
                da = min(24, 64 - 8 * dv)
                if amax + da >= 8 * s - 7261 and v + dv >= 927 - s + k:
                    witness = dict(alu=amax, valu=v, drain_alu=da, drain_valu=dv)
                    break
            if witness:
                break
        if witness:
            out.append({"shift_count": s, "relaxation_witness": witness})
    return out


def source_middle_audit(raw):
    spec = importlib.util.spec_from_file_location(
        "resource_mix_project", ROOT / "docs/research/native-resource-mix/project.py"
    )
    resource_mix = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(resource_mix)
    uncapped = cp_model_pb2.CpModelProto.FromString(raw)
    aggregate = resource_mix.aggregate_rows(uncapped, task_list(uncapped))
    alu, valu = aggregate["cumul_alu"], aggregate["cumul_valu"]
    require((alu["offset"], valu["offset"]) == (3239, 6177), "unexpected arithmetic offsets")
    require(
        alu["count_terms"]
        == [
            {"family": "const_choice_enc_", "coefficient": 1, "count": 3},
            {"family": "shift_", "coefficient": 8, "count": 3816},
        ],
        "unexpected ALU count formula",
    )
    require(
        valu["count_terms"]
        == [
            {"family": "cse_sub_active_", "coefficient": 1, "count": 67},
            {"family": "select_choice_", "coefficient": 1, "count": 256},
            {"family": "shift_", "coefficient": -1, "count": 3816},
        ],
        "unexpected VALU count formula",
    )
    p = cp_model_pb2.CpModelProto.FromString(raw)
    objective_cap(p, 882)
    booleans = {i for i, v in enumerate(p.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(p, booleans)
    alternatives = consumer_disjunctions(p, booleans)
    _, _, bounds, ordinary, guarded, conditional = tighten(p)
    drain = drain_bound(p, 882, bounds, ordinary, guarded, conditional)
    require(drain["three_clock_arithmetic_upper"] == 64, "unexpected drain bound")
    require(drain["required_arithmetic_lanes"] == 52655, "unexpected compulsory work")
    n = len(p.variables)
    strengthened = []
    for issue in resource_issues(p, bounds, conditional):
        deadline = issue.deadline
        for consumers in alternatives.get(issue.guard, ()):
            end = n + issue.start
            deadline = min(
                deadline, max(-max(bounds[end], conditional.get(arm, {}).get(end, bounds[end])) for arm in consumers)
            )
        strengthened.append(replace(issue, deadline=deadline))
    optional = interior_optional_work(strengthened, 4, 879)
    families = Counter(p.variables[max(i, ~i)].name.rsplit("_", 1)[0] for i in optional)
    require(families == {"select_choice": 256, "cse_sub_active": 67}, "unexpected optional middle family")
    require(all(weight == 8 for weight in optional.values()), "unexpected optional issue weight")
    return {
        "start": 4,
        "stop": 879,
        "families": dict(families),
        "guards": len(optional),
        "source_alu_offset": alu["offset"],
        "source_valu_offset": valu["offset"],
        "drain_weighted_upper": drain["three_clock_arithmetic_upper"],
        "core_arithmetic_lanes": drain["required_arithmetic_lanes"],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("source", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--budget", type=float, default=4)
    args = ap.parse_args()
    if not math.isfinite(args.budget) or args.budget <= 0:
        ap.error("budget must be finite and positive")
    raw = read_model(args.source)
    args.output.mkdir()
    middle_audit = source_middle_audit(raw)
    rows = []
    for threshold in (11, 12, 13, 14, 15):
        row = run(raw, threshold, args.budget)
        rows.append(row)
        print(json.dumps({k: v for k, v in row.items() if k != "witnessed"}), flush=True)
    result = {
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "horizon": 882,
        "width": 4,
        "frontier": rows,
        "middle_audit": middle_audit,
        "feasible_shift_counts_by_k": {str(k): feasible_pairs(rows, k) for k in range(6)},
    }
    (args.output / "receipt.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
