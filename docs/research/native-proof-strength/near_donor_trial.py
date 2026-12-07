"""Compare two soft native hints on identical original-variable H882 decisions."""

import argparse
from collections import Counter
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import sys

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from composite_decision import checked_donor, digest, verified_candidates
from endpoint import read_model, require
from joint_flow import active, in_domain, replay
from optimizer import MIN, linear
from prefix import CAPACITY, task_list
from scripts.research.cpsat_proto_ops import to_solver_model

GUIDE_SHA256 = "76ff830c7fbf69986a16326d908d2f3cb685b22fa2daac8002e4037bfc16e205"
HORIZON = 882
HINT_CONFLICT_LIMIT = 1


def enabled(values, guard):
    return guard is None or values[max(guard, ~guard)] == int(guard >= 0)


def check_pure_native_modes(source, binary, assignment):
    counts = Counter()
    for row in source.constraints:
        if not all(max(g, ~g) in binary for g in row.enforcement_literal):
            continue
        if not active(row.enforcement_literal, assignment):
            continue
        if row.HasField("linear") and all(i in binary for i in row.linear.vars):
            total = sum(
                assignment[i] * coefficient for i, coefficient in zip(row.linear.vars, row.linear.coeffs, strict=True)
            )
            require(in_domain(total, row.linear.domain), "guidance violates a source Boolean linear row")
            counts["linear"] += 1
        for field, combine in (("bool_or", any), ("bool_and", all)):
            if row.HasField(field):
                literals = getattr(row, field).literals
                if all(max(g, ~g) in binary for g in literals):
                    require(
                        combine(active([g], assignment) for g in literals), "guidance violates a source Boolean row"
                    )
                    counts[field] += 1
    return counts


def prepare(source, old, guide_raw, fixture, goal, shifts):
    require(sha256(guide_raw).hexdigest() == GUIDE_SHA256, "different 907-shift guidance")
    values = json.loads(guide_raw)
    initial = fixture["original_values"]
    require(
        len(values) == len(initial) == len(source.variables) == fixture["original_variable_count"],
        "guidance length differs from source",
    )
    require(all(type(v) is int for v in values), "noninteger guidance coordinate")
    require(
        goal == fixture["makespan_index"] and shifts == fixture["total_shifted_ops_index"], "different source anchors"
    )
    require(values[goal] == HORIZON and values[shifts] == 907, "different guidance query")
    binary = {i for i, var in enumerate(source.variables) if list(var.domain) == [0, 1]}
    require(binary == set(fixture["binary_source_ids"]), "binary source IDs differ")
    require(
        all(values[i] in (0, 1) and values[i] == initial[i] for i in binary), "guidance changes the original mode tuple"
    )
    tasks = task_list(source)
    old_clocks = {clock for _, clock, guard in tasks if enabled(old, guard)}
    guide_clocks = {clock for _, clock, guard in tasks if enabled(values, guard)}
    require(guide_clocks == set(fixture["active_issue_clock_ids"]), "guidance issue-clock IDs differ")
    loads = Counter((engine, values[clock]) for engine, clock, guard in tasks if enabled(values, guard))
    require(
        all(0 <= tick < HORIZON and load <= CAPACITY[engine] for (engine, tick), load in loads.items()),
        "guidance original engine calendar does not fit",
    )
    endpoints = {i for i in guide_clocks if initial[i] < 14 or initial[i] >= HORIZON - 3}
    require(all(values[i] == initial[i] for i in endpoints), "guidance changed fixture endpoints")
    common = old_clocks & guide_clocks
    chosen = sorted((binary | common) - {goal, shifts})
    names = [source.variables[i].name for i in chosen]
    require(all(names) and len(set(names)) == len(chosen), "missing or repeated source hint variable name")
    for donor in (old, values):
        require(
            all(in_domain(donor[i], source.variables[i].domain) for i in chosen),
            "hint coordinate outside source domain",
        )
    mode_check = check_pure_native_modes(source, binary, values)
    raw_replay = replay(source, values)
    report = {
        "guide_sha256": GUIDE_SHA256,
        "guide_issue_clocks": len(guide_clocks),
        "control_issue_clocks": len(old_clocks),
        "common_clock_coordinates": len(common),
        "native_binary_coordinates": len(binary),
        "hint_coordinates": len(chosen),
        "active_issue_counts": {name: sum(load for (e, _), load in loads.items() if e == name) for name in CAPACITY},
        "changed_hint_values": sum(old[i] != values[i] for i in chosen),
        "hint_name_index_sha256": sha256(json.dumps(list(zip(chosen, names, strict=True))).encode()).hexdigest(),
        "whole_guide_violations": sum(raw_replay["violations"].values()),
        "replayed_pure_mode_rows": dict(mode_check),
    }
    return chosen, values, report


def solve(arm, conditioned, source, source_bytes, selected, values, goal, budget, out):
    model = cp_model_pb2.CpModelProto()
    model.CopyFrom(conditioned)
    model.solution_hint.vars.extend(selected)
    model.solution_hint.values.extend(values[i] for i in selected)
    cleared = cp_model_pb2.CpModelProto()
    cleared.CopyFrom(model)
    cleared.ClearField("solution_hint")
    require(cleared == conditioned, "matching model changed beyond soft hint")
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    solver.parameters.log_search_progress = True
    solver.parameters.log_to_stdout = True
    solver.parameters.hint_conflict_limit = HINT_CONFLICT_LIMIT
    require(
        solver.parameters.linearization_level == 1
        and not solver.parameters.repair_hint
        and not solver.parameters.fix_variables_to_their_hinted_value,
        "unexpected hint policy",
    )
    print(json.dumps({"start": arm, "hinted_model_sha256": digest(model)}), flush=True)
    actual = to_solver_model(model)
    sys.stdout.flush()
    with (out / f"{arm}.log").open("x+", buffering=1) as log:
        saved = os.dup(1)
        try:
            os.dup2(log.fileno(), 1)
            status = solver.solve(actual)
        finally:
            os.dup2(saved, 1)
            os.close(saved)
        log.seek(0)
        log_text = log.read()
    response = solver.response_proto
    require(status != cp_model.MODEL_INVALID, response.solution_info)
    cuts = re.search(r"'main':\s+\d+\s+[0-9']+\s+([0-9']+)", log_text.partition("Lp stats")[2])
    result = {
        "arm": arm,
        "status": solver.status_name(status),
        "model_sha256": digest(model),
        "budget": budget,
        "deterministic_time": response.deterministic_time,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
        "restarts": response.num_restarts,
        "integer_propagations": response.num_integer_propagations,
        "lp_iterations": response.num_lp_iterations,
        "lp_cuts": int(cuts[1].replace("'", "")) if cuts else 0,
        "fingerprints": re.findall(r"model_fingerprint: (0x[0-9a-f]+)", log_text),
        "hint_events": [
            re.sub(r" at [0-9.]+s$", "", line)
            for line in log_text.splitlines()
            if line.startswith(("Starting subsolver", "The solution hint")) or "[hint]" in line
        ],
    }
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        witness = list(response.solution)
        require(
            witness[goal] <= HORIZON and not replay(source, witness)["violations"], "source replay rejected witness"
        )
        directory = out / f"{arm}-replay"
        directory.mkdir()
        with (directory / "model.pb").open("xb") as output:
            output.write(source_bytes)
        with (directory / "solution.json").open("x") as output:
            json.dump(witness, output)
        result.update(makespan=witness[goal], source_replay=True)
    print(json.dumps(result), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "manifest", "donor", "guidance", "fixture", "out"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--budget", type=float, default=12)
    args = parser.parse_args()
    require(math.isfinite(args.budget) and args.budget > 0, "invalid deterministic budget")
    raw = read_model(args.source)
    manifest = json.loads(read_model(args.manifest))
    source, _, composite = verified_candidates(raw, manifest)
    old, goal, shifts = checked_donor(source, composite, read_model(args.donor))
    fixture = json.loads(read_model(args.fixture))
    require(fixture["source_sha256"] == sha256(raw).hexdigest(), "fixture source hash differs")
    selected, guide, guide_proof = prepare(source, old, read_model(args.guidance), fixture, goal, shifts)
    require(
        composite.HasField("objective")
        and not composite.objective.domain
        and not composite.HasField("floating_point_objective"),
        "cannot drop a restricting objective",
    )
    composite.ClearField("objective")
    composite.ClearField("solution_hint")
    linear(composite, "matched_native_makespan_cap", [(goal, 1)], MIN, HORIZON)
    print(
        json.dumps(
            {
                "source_sha256": sha256(raw).hexdigest(),
                "unhinted_conditioned_sha256": digest(composite),
                "horizon_cap": HORIZON,
                "ortools": ortools.__version__,
                "guide": guide_proof,
                "same_hint_mask": True,
                "solver_workers": 1,
                "seed": 0,
                "hint_conflict_limit": HINT_CONFLICT_LIMIT,
            }
        ),
        flush=True,
    )
    solve("partial-s905", composite, source, raw, selected, old, goal, args.budget, args.out)
    solve("partial-s907", composite, source, raw, selected, guide, goal, args.budget, args.out)


if __name__ == "__main__":
    main()
