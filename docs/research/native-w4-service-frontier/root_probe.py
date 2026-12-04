#!/usr/bin/env python3
"""Compare raw H882/K5 root domains with and without the proved workload cut."""

import argparse
import gzip
import hashlib
import json
import re
from pathlib import Path
import sys

from google.protobuf import text_format
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from scripts.research.solver_budget import budget_stop  # noqa: E402

SHA = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
MAX = (1 << 63) - 1


def make(raw, variant):
    p = cp_model_pb2.CpModelProto.FromString(raw)
    shifts = [i for i, v in enumerate(p.variables) if re.fullmatch(r"shift_\d+", v.name)]
    extras = [i for i, v in enumerate(p.variables) if re.fullmatch(r"(select_choice|cse_sub_active)_\d+", v.name)]
    if len(shifts) != 3816 or len(extras) != 323 or any(list(p.variables[i].domain) != [0, 1] for i in shifts + extras):
        raise ValueError("unexpected source mode variables")
    total = next(i for i, v in enumerate(p.variables) if v.name == "total_shifted_ops")
    definition = [c for c in p.constraints if c.name == "total_shifted_ops_definition"]
    if len(definition) != 1 or definition[0].enforcement_literal or not definition[0].HasField("linear"):
        raise ValueError("missing unconditional total shift definition")
    row = definition[0].linear
    expected = {i: 1 for i in shifts}
    expected[total] = -1
    if (
        list(row.domain) != [0, 0]
        or len(row.vars) != len(expected)
        or dict(zip(row.vars, row.coeffs, strict=True)) != expected
    ):
        raise ValueError("unexpected total shift definition")
    makespan = next(i for i, v in enumerate(p.variables) if v.name == "makespan")
    row = p.constraints.add(name="experiment_h882").linear
    row.vars.append(makespan)
    row.coeffs.append(1)
    row.domain.extend([-(1 << 63), 882])
    row = p.constraints.add(name="experiment_k5").linear
    row.vars.extend(extras)
    row.coeffs.extend([1] * len(extras))
    row.domain.extend([5, 5])
    shared = None
    if variant == "full_sum":
        row = p.constraints.add(name="experiment_shift_plus_k_le_920").linear
        row.vars.extend(shifts + extras)
        row.coeffs.extend([1] * (len(shifts) + len(extras)))
        row.domain.extend([-(1 << 63), 920])
    elif variant == "shared_count":
        shared = len(p.variables)
        p.variables.add(name="experiment_k_count").domain.extend([0, 323])
        row = p.constraints.add(name="experiment_k_count_definition").linear
        row.vars.extend([shared] + extras)
        row.coeffs.extend([1] + [-1] * len(extras))
        row.domain.extend([0, 0])
        row = p.constraints.add(name="experiment_shift_plus_k_le_920").linear
        row.vars.extend([total, shared])
        row.coeffs.extend([1, 1])
        row.domain.extend([-(1 << 63), 920])
    elif variant != "original":
        raise ValueError("unknown variant")
    p.ClearField("objective")
    p.ClearField("solution_hint")
    return p, shifts, extras, makespan, total, shared


def run(raw, variant, budget):
    p, shifts, extras, makespan, total, shared = make(raw, variant)
    model = cp_model.CpModel()
    model.proto.parse_text_format(text_format.MessageToString(p))
    error = model.validate()
    if error:
        raise ValueError(error)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    solver.parameters.max_time_in_seconds = 300
    solver.parameters.stop_after_root_propagation = True
    solver.parameters.fill_tightened_domains_in_response = True
    status = solver.solve(model)
    r = solver.response_proto
    name = solver.status_name(status)
    domains = list(r.tightened_variables)
    valid = len(domains) == len(p.variables)
    return {
        "status": name,
        "stop": budget_stop(name, r.deterministic_time, budget, r.wall_time, 300),
        "deterministic_time": r.deterministic_time,
        "budget": budget,
        "branches": r.num_branches,
        "conflicts": r.num_conflicts,
        "reported_domains": valid,
        "shift_domains": [list(domains[i].domain) for i in shifts] if valid else None,
        "extra_domains": [list(domains[i].domain) for i in extras] if valid else None,
        "makespan_domain": list(domains[makespan].domain) if valid else None,
        "total_shifted_domain": list(domains[total].domain) if valid else None,
        "shared_k_domain": list(domains[shared].domain) if valid and shared is not None else None,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("source", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--budget", type=float, default=4)
    args = ap.parse_args()
    if not 0 < args.budget < float("inf"):
        ap.error("budget must be finite and positive")
    raw = gzip.decompress(args.source.read_bytes())
    if hashlib.sha256(raw).hexdigest() != SHA:
        raise ValueError("unexpected source hash")
    args.output.mkdir()
    rows = {variant: run(raw, variant, args.budget) for variant in ("original", "full_sum", "shared_count")}
    (args.output / "root.json").write_text(json.dumps({"source_sha256": SHA, "arms": rows}, indent=2) + "\n")
    for label, row in rows.items():
        print(label, json.dumps({k: v for k, v in row.items() if not k.endswith("_domains")}), flush=True)


if __name__ == "__main__":
    main()
