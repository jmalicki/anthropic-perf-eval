#!/usr/bin/env python3
"""Prove four-tick compulsory vector ceilings under one native ternary arm."""

import argparse
import gzip
import hashlib
import json
import math
import re
import runpy
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

M = runpy.run_path(str(Path(__file__).resolve().parents[1] / "native-w4-service-frontier/study.py"))
SHA, build, check_assignment, calendar, task_list, budget_stop = (
    M[k] for k in ("SHA", "build", "check_assignment", "calendar", "task_list", "budget_stop")
)


def sites(raw):
    p = cp_model_pb2.CpModelProto.FromString(raw)
    choices = []
    for row in p.constraints:
        if row.enforcement_literal or not row.HasField("linear") or list(row.linear.domain) != [1, 1]:
            continue
        r = row.linear
        if len(r.vars) != 3 or list(r.coeffs) != [1, 1, 1]:
            continue
        matches = [re.fullmatch(r"const_choice_enc_(\d+)_([012])", p.variables[i].name) for i in r.vars]
        if (
            not all(matches)
            or len({m.group(1) for m in matches}) != 1
            or {m.group(2) for m in matches} != {"0", "1", "2"}
        ):
            continue
        if any(list(p.variables[i].domain) != [0, 1] for i in r.vars):
            raise ValueError("non-Boolean encoding choice")
        indices = {int(m.group(2)): i for m, i in zip(matches, r.vars, strict=True)}
        task_map = {
            i: [(engine, clock) for engine, clock, guard in task_list(p) if guard == i] for i in indices.values()
        }
        if any(len(task_map[indices[k]]) != 1 for k in range(3)):
            raise ValueError("unexpected encoding issue memberships")
        if [task_map[indices[k]][0][0] for k in range(3)] != ["cumul_load", "cumul_flow", "cumul_alu"]:
            raise ValueError("unexpected encoding engine order")
        if len({task_map[indices[k]][0][1] for k in range(3)}) != 1:
            raise ValueError("encoding arms do not share an issue clock")
        choices.append(
            {
                "site": matches[0].group(1),
                "indices": indices,
                "clock": task_map[indices[0]][0][1],
                "source_row": row.name,
            }
        )
    if len(choices) != 3:
        raise ValueError("expected exactly three source ternary sites")
    return sorted(choices, key=lambda x: int(x["site"]))


def build_arm(raw, site, arm):
    model, source, symbols, terms, encoding, lags = build(raw, 0)
    # Keep every other source choice free; the single selected arm is the tested premise.
    model.add(symbols["guards"][site["indices"][arm]] == 1)
    model.maximize(sum(terms["cumul_valu"]))
    return model, source, symbols, terms, encoding, lags


def make_witness(model, source, symbols, terms, values, all_sites):
    check_assignment(model, values)
    modes = []
    for other in all_sites:
        present = [k for k, i in other["indices"].items() if values[symbols["guards"][i].index]]
        if len(present) != 1:
            raise ValueError("invalid source mode choice")
        modes.append(("load", "flow", "alu")[present[0]])
    engines, lanes = calendar(source, symbols, 4, values)
    return {
        "alu": sum(values[v.index] for v in terms["cumul_alu"]),
        "valu": sum(values[v.index] for v in terms["cumul_valu"]),
        "mode_triple": modes,
        "engine_counts": engines,
        "core_lanes": lanes,
        "assignment_hex": bytes(values).hex(),
    }


def write_receipt(output, receipt):
    with (output / "receipt.json").open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(receipt, indent=2) + "\n")


def solve(raw, site, arm, budget, all_sites):
    model, source, symbols, terms, encoding, lags = build_arm(raw, site, arm)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.linearization_level = 2
    solver.parameters.max_deterministic_time = budget
    solver.parameters.max_time_in_seconds = 300
    status = solver.solve(model)
    r = solver.response_proto
    name = solver.status_name(status)
    if name == "MODEL_INVALID":
        raise ValueError(r.solution_info)
    upper = None
    witness = None
    if name in ("OPTIMAL", "FEASIBLE"):
        upper = min(16, math.ceil(r.best_objective_bound))
        values = list(r.solution)
        witness = make_witness(model, source, symbols, terms, values, all_sites)
        if witness["valu"] != round(solver.objective_value):
            raise ValueError("witness objective mismatch")
    return {
        "site": site["site"],
        "arm": ["load", "flow", "alu"][arm],
        "source_choice_index": site["indices"][arm],
        "source_exact_one": site["source_row"],
        "status": name,
        "upper": upper,
        "witness": witness,
        "deterministic_time": r.deterministic_time,
        "stop": budget_stop(name, r.deterministic_time, budget, r.wall_time, 300),
        "budget": budget,
        "branches": r.num_branches,
        "conflicts": r.num_conflicts,
        "encoding_rows": encoding,
        "lag_counts": lags,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("source", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--budget", type=float, default=2)
    args = ap.parse_args()
    if not 0 < args.budget < float("inf"):
        ap.error("budget must be finite and positive")
    raw = gzip.decompress(args.source.read_bytes())
    if hashlib.sha256(raw).hexdigest() != SHA:
        raise ValueError("source digest mismatch")
    args.output.mkdir()
    results = []
    all_sites = sites(raw)
    for site in all_sites:
        for arm in range(3):
            row = solve(raw, site, arm, args.budget, all_sites)
            results.append(row)
            print(json.dumps({k: v for k, v in row.items() if k != "witness"}), flush=True)
    write_receipt(args.output, {"source_sha256": SHA, "horizon": 882, "width": 4, "arms": results})


if __name__ == "__main__":
    main()
