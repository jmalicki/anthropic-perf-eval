#!/usr/bin/env python3
"""Find a source-level no-good for the archived W6 calendar in the W7 projection."""

import argparse
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
from math import isfinite
from pathlib import Path

from ortools import __version__ as ortools_version
from ortools.sat.python import cp_model

# The native-proof-strength tooling also imports a separate study.py as study.
spec = spec_from_file_location("k5_startup_study", Path(__file__).with_name("study.py"))
assert spec is not None and spec.loader is not None
study = module_from_spec(spec)
spec.loader.exec_module(study)
from scripts.research.solver_budget import budget_stop


def issue_record(source, key):
    proto, *_, tasks = source
    task, tick = key
    resource, clock, literal = tasks[task]
    guard = None if literal is None else proto.variables[max(literal, ~literal)].name
    return {
        "tick": tick,
        "resource": resource,
        "clock": proto.variables[clock].name,
        "source_clock_index": clock,
        "guard": guard,
        "source_guard_literal": literal,
    }


def solve(template, pins, budget, *, assumptions=False, hints=None, clause=()):
    model = template.clone()
    if hints is not None:
        for i, value in sorted(hints.items()):
            model.add_hint(model.get_int_var_from_proto_index(i), value)
    pinned = [model.get_int_var_from_proto_index(i) for i in pins]
    if assumptions:
        model.add_assumptions(pinned)
    else:
        for symbol in pinned:
            model.add(symbol == 1)
    if clause:
        model.add_bool_or([~model.get_int_var_from_proto_index(i) for i in clause])
    solver = cp_model.CpSolver()
    params = solver.parameters
    params.num_workers = 1
    params.random_seed = 0
    params.linearization_level = 2
    params.max_deterministic_time = budget
    params.max_time_in_seconds = 180
    status = solver.solve(model)
    response = solver.response_proto
    study.require(status != cp_model.MODEL_INVALID, response.solution_info)
    name = solver.status_name(status)
    values = None
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        values = list(response.solution)
        study.check_assignment(model, values)
        study.require(all(values[i] for i in pins), "witness violates pin")
    core = None
    if assumptions and status == cp_model.INFEASIBLE:
        core = solver.sufficient_assumptions_for_infeasibility()
        study.require(set(core) <= set(pins), "core contains a foreign literal")
    return (
        name,
        core,
        values,
        {
            "status": name,
            "budget": budget,
            "deterministic_time": response.deterministic_time,
            "stop": budget_stop(name, response.deterministic_time, budget, response.wall_time, 180),
            "branches": response.num_branches,
            "conflicts": response.num_conflicts,
            "boolean_propagations": response.num_binary_propagations,
            "integer_propagations": response.num_integer_propagations,
            "lp_iterations": response.num_lp_iterations,
        },
    )


def inputs():
    original, source, symbols, *_ = study.build(7, True, True)
    archive = Path(__file__).with_name("w6-witness.json.gz")
    raw = archive.read_bytes()
    old, prior = study.read_hint_bytes(raw, 7)
    hints, archived = {}, []
    for family in ("thresholds", "guards", "issues"):
        for key, variable in old[family].items():
            current = symbols[family].get(key)
            value = prior[variable.index]
            early_issue = family == "issues" and key[1] < 4 and value
            if current is None:
                study.require(not early_issue, "an archived early issue disappeared from W7")
                continue
            hints[current.index] = value
            if early_issue:
                archived.append((key, current.index))
    archived.sort(key=lambda entry: (entry[0][1], entry[0][0]))
    study.require(len(archived) == 45, "unexpected archived calendar")
    return original, source, hints, archived, sha256(raw).hexdigest()


def run(budget, unrestricted_budget):
    original, source, hints, archived, digest = inputs()
    records = {index: issue_record(source, key) for key, index in archived}
    by_pin = list(records)
    print(
        json.dumps(
            {
                "source_sha256": study.SHA,
                "archive_sha256": digest,
                "ortools_version": ortools_version,
                "width": 7,
                "floors": True,
                "split": True,
                "workers": 1,
                "seed": 0,
                "linearization_level": 2,
                "unrestricted_hint_values": len(hints),
                "archived_issues": [dict(index=i, **row) for i, row in records.items()],
            }
        ),
        flush=True,
    )

    def probe(label, pins, limit=budget, **options):
        result = solve(original, pins, limit, **options)
        _, core, values, stats = result
        row = {"arm": label, "pins": pins, **stats}
        if core is not None:
            row["core"] = core
        if values is not None:
            row["assignment_hex"] = bytes(values).hex()
            row["witness_sha256"] = sha256(bytes(values)).hexdigest()
        print(json.dumps(row), flush=True)
        return result

    status, _, _, _ = probe("archived calendar", by_pin, hints=hints)
    study.require(status == "INFEASIBLE", "failed to replay archived conflict")
    status, core, _, _ = probe("assumption core", by_pin, assumptions=True)
    if status == "INFEASIBLE":
        study.require(core, "empty assumption core would refute the unrestricted projection")
        chosen = [i for i in by_pin if i in set(core)]
        if probe("audit assumption core", chosen)[0] == "INFEASIBLE":
            by_pin = chosen
    # Remove consecutive groups first, then single issues. A timeout leaves an issue in place.
    for size in (8, 4, 2, 1):
        for offset in range(len(by_pin) - 1, -1, -size):
            removed = set(by_pin[max(0, offset + 1 - size) : offset + 1])
            trial = [pin for pin in by_pin if pin not in removed]
            if removed and trial and probe("deletion", trial)[0] == "INFEASIBLE":
                by_pin = trial
    study.require(probe("audit final no-good", by_pin)[0] == "INFEASIBLE", "unconfirmed no-good")
    print(json.dumps({"no_good": [dict(index=i, **records[i]) for i in by_pin]}), flush=True)
    if unrestricted_budget:
        probe("unrestricted", [], unrestricted_budget, hints=hints)
        probe("unrestricted with implied no-good", [], unrestricted_budget, hints=hints, clause=by_pin)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=float, default=0.5)
    parser.add_argument("--unrestricted-budget", type=float, default=2)
    args = parser.parse_args()
    if not isfinite(args.budget) or args.budget <= 0:
        parser.error("--budget must be finite and positive")
    if not isfinite(args.unrestricted_budget) or args.unrestricted_budget < 0:
        parser.error("--unrestricted-budget must be finite and nonnegative")
    run(args.budget, args.unrestricted_budget)


if __name__ == "__main__":
    main()
