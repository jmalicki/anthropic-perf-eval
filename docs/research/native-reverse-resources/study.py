#!/usr/bin/env python3
"""Compare the original resource calendars with a global time reversal."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path

from google.protobuf import text_format
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

SOURCE = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
TYPES = {"linear", "interval", "lin_max", "bool_or", "cumulative", "no_overlap"}


def mirror_expr(dst, src, origin):
    dst.CopyFrom(src)
    dst.coeffs[:] = [-v for v in src.coeffs]
    dst.offset = origin - src.offset


def reverse(p, origin=12027):
    for c in p.constraints:
        if c.WhichOneof("constraint") not in TYPES:
            raise ValueError("unsupported constraint type")
        if c.HasField("interval"):
            old = cp_model_pb2.IntervalConstraintProto()
            old.CopyFrom(c.interval)
            mirror_expr(c.interval.start, old.end, origin)
            mirror_expr(c.interval.end, old.start, origin)
    return p


def solve(proto, budget, output, arm):
    model = cp_model.CpModel()
    model.proto.parse_text_format(text_format.MessageToString(proto))
    error = model.validate()
    if error:
        raise ValueError(error)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    solver.parameters.max_time_in_seconds = 600
    solver.parameters.linearization_level = 2
    solver.parameters.cp_model_probing_level = 2
    solver.parameters.log_search_progress = True
    status = solver.solve(model)
    r = solver.response_proto
    result = {
        "source_sha256": SOURCE,
        "arm": arm,
        "status": solver.status_name(status),
        "objective": solver.objective_value if status in (cp_model.FEASIBLE, cp_model.OPTIMAL) else None,
        "bound": solver.best_objective_bound if status in (cp_model.FEASIBLE, cp_model.OPTIMAL) else None,
        "deterministic_time": r.deterministic_time,
        "branches": r.num_branches,
        "conflicts": r.num_conflicts,
        "integer_propagations": r.num_integer_propagations,
        "lp_iterations": r.num_lp_iterations,
    }
    if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        (output / "solution.json").write_text(json.dumps(list(r.solution)))
    (output / "report.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result), flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--budget", type=float, default=4)
    args = ap.parse_args()
    raw = gzip.decompress(args.model.read_bytes())
    if hashlib.sha256(raw).hexdigest() != SOURCE:
        raise ValueError("unexpected native model digest")
    original = cp_model_pb2.CpModelProto.FromString(raw)
    hinted = set(original.solution_hint.vars)
    for i, var in enumerate(original.variables):
        if i not in hinted:
            if len(var.domain) != 2 or var.domain[0] != var.domain[1]:
                raise ValueError("hint missing non-singleton variable")
            original.solution_hint.vars.append(i)
            original.solution_hint.values.append(var.domain[0])
    modified = cp_model_pb2.CpModelProto.FromString(original.SerializeToString())
    reverse(modified)
    again = cp_model_pb2.CpModelProto.FromString(modified.SerializeToString())
    reverse(again)
    if again.SerializeToString(deterministic=True) != original.SerializeToString(deterministic=True):
        raise ValueError("double reversal did not reproduce input")
    args.output.mkdir()
    for name, model in (("control", original), ("reversed", modified)):
        output = args.output / name
        output.mkdir()
        print("ARM", name, flush=True)
        solve(model, args.budget, output, name)


if __name__ == "__main__":
    main()
