#!/usr/bin/env python3
"""Translate integer variable coordinates around a complete native hint."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path

from google.protobuf import text_format
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

MIN, MAX = -(1 << 63), (1 << 63) - 1


def translate(p):
    if p.assumptions or p.objective.domain or p.HasField("floating_point_objective"):
        raise ValueError("unsupported assumptions or objective")
    hint = dict(zip(p.solution_hint.vars, p.solution_hint.values, strict=True))
    for i, v in enumerate(p.variables):
        if i not in hint and len(v.domain) == 2 and v.domain[0] == v.domain[1]:
            hint[i] = v.domain[0]
    if len(hint) != len(p.variables):
        raise ValueError("hint cannot be completed with singleton domains")
    # Boolean literals retain their representation. Every other variable x becomes d=x-h.
    shift = [0 if list(v.domain) == [0, 1] else hint[i] for i, v in enumerate(p.variables)]
    for ct in p.constraints:
        literals = list(ct.enforcement_literal)
        if ct.HasField("bool_or"):
            literals.extend(ct.bool_or.literals)
        if any(shift[i if i >= 0 else -i - 1] for i in literals):
            raise ValueError("a shifted variable is used as a Boolean literal")
    for i, v in enumerate(p.variables):
        v.domain[:] = [x - shift[i] for x in v.domain]

    def expr(e):
        e.offset += sum(shift[i] * c for i, c in zip(e.vars, e.coeffs, strict=True))

    for ct in p.constraints:
        typ = ct.WhichOneof("constraint")
        if typ == "linear":
            a = sum(shift[i] * c for i, c in zip(ct.linear.vars, ct.linear.coeffs, strict=True))
            ct.linear.domain[:] = [x if x in (MIN, MAX) else x - a for x in ct.linear.domain]
        elif typ == "interval":
            for e in (ct.interval.start, ct.interval.size, ct.interval.end):
                expr(e)
        elif typ == "lin_max":
            expr(ct.lin_max.target)
            for e in ct.lin_max.exprs:
                expr(e)
        elif typ == "cumulative":
            expr(ct.cumulative.capacity)
            for e in ct.cumulative.demands:
                expr(e)
        elif typ not in ("no_overlap", "bool_or"):
            raise ValueError(f"unsupported constraint {typ}")
    p.objective.offset += sum(shift[i] * c for i, c in zip(p.objective.vars, p.objective.coeffs, strict=True))
    for strategy in p.search_strategy:
        for e in strategy.exprs:
            expr(e)
    del p.solution_hint.vars[:]
    del p.solution_hint.values[:]
    for i in range(len(p.variables)):
        p.solution_hint.vars.append(i)
        p.solution_hint.values.append(hint[i] - shift[i])
    return shift


def main():
    a = argparse.ArgumentParser()
    a.add_argument("model", type=Path)
    a.add_argument("output", type=Path)
    a.add_argument("--budget", type=float, default=16)
    args = a.parse_args()
    raw = gzip.decompress(args.model.read_bytes())
    if hashlib.sha256(raw).hexdigest() != "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7":
        raise ValueError("unexpected native model digest")
    p = cp_model_pb2.CpModelProto.FromString(raw)
    shift = translate(p)
    # Undo the same coordinate substitution and compare every original proto field.
    original = cp_model_pb2.CpModelProto.FromString(raw)
    inverse = cp_model_pb2.CpModelProto.FromString(p.SerializeToString())
    inverse.solution_hint.values[:] = [-x for x in shift]
    translate(inverse)
    original.ClearField("solution_hint")
    inverse.ClearField("solution_hint")
    if original.SerializeToString(deterministic=True) != inverse.SerializeToString(deterministic=True):
        raise ValueError("coordinate round-trip did not reconstruct the source model")
    args.output.mkdir()
    (args.output / "translated.pb").write_bytes(p.SerializeToString(deterministic=True))
    model = cp_model.CpModel()
    model.proto.parse_text_format(text_format.MessageToString(p))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = args.budget
    solver.parameters.max_time_in_seconds = 600
    solver.parameters.linearization_level = 2
    solver.parameters.cp_model_probing_level = 2
    solver.parameters.log_search_progress = True
    status = solver.solve(model)
    r = solver.response_proto
    out = {
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "status": solver.status_name(status),
        "shifted_variables": sum(x != 0 for x in shift),
        "objective": solver.objective_value if status in (cp_model.FEASIBLE, cp_model.OPTIMAL) else None,
        "bound": solver.best_objective_bound,
        "deterministic_time": r.deterministic_time,
        "branches": r.num_branches,
        "conflicts": r.num_conflicts,
        "integer_propagations": r.num_integer_propagations,
        "lp_iterations": r.num_lp_iterations,
    }
    if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        (args.output / "solution.json").write_text(
            json.dumps([int(v) + h for v, h in zip(r.solution, shift, strict=True)])
        )
    (args.output / "report.json").write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main()
