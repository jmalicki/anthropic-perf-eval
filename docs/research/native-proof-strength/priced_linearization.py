"""Compare CP-SAT linearization on the exact #569 conditioned priced model."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from endpoint import read_model, require
from global_service import build
from optimizer import linear
from priced_decision import digest, to_solver_model
from priced_service import strengthen


def run(model, source, goal, experiment, level, out, reference):
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = 32
    solver.parameters.log_search_progress = True
    require(solver.parameters.linearization_level == 1, "OR-Tools linearization default changed")
    require(solver.parameters.hint_conflict_limit == 10, "OR-Tools hint default changed")
    require(not solver.parameters.repair_hint, "OR-Tools repair_hint default changed")
    use_native_log = experiment == "hint"
    default = 10 if use_native_log else 1
    parameter = "hint_conflict_limit" if use_native_log else "linearization_level"
    solver.parameters.log_to_stdout = use_native_log
    if level != default:
        setattr(solver.parameters, parameter, level)
    arm = f"hint{level}" if use_native_log else f"level{level}"
    with (out / f"{arm}.log").open("x+", buffering=1) as log:
        if use_native_log:
            # Capture the native local logger, including the main search phase boundaries.
            sys.stdout.flush()
            native_stdout = 1
            original_stdout = os.dup(native_stdout)
            try:
                os.dup2(log.fileno(), native_stdout)
                status = solver.solve(to_solver_model(model))
            finally:
                os.dup2(original_stdout, native_stdout)
                os.close(original_stdout)
        else:
            solver.log_callback = lambda event: print(event, file=log, flush=True)
            status = solver.solve(to_solver_model(model))
        # Read the same file we wrote. A path replacement cannot change this arm's receipt.
        log.seek(0)
        log_text = log.read()
    response = solver.response_proto
    require(status != cp_model.MODEL_INVALID, response.solution_info)
    stats = {
        parameter: level,
        "status": solver.status_name(status),
        "parameters": str(solver.parameters),
        "deterministic_time": response.deterministic_time,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
        "binary_propagations": response.num_binary_propagations,
        "integer_propagations": response.num_integer_propagations,
        "restarts": response.num_restarts,
        "lp_iterations": response.num_lp_iterations,
    }
    presolve, *remaining = log_text.split("Presolve summary:", 1)
    symmetry_time = r"Symmetry computation done\. time: [0-9.e+-]+ dtime: ([0-9.e+-]+)"
    stats["presolve_reported_symmetry_deterministic_time"] = [
        float(value) for value in re.findall(symmetry_time, presolve)
    ]
    stats["later_reported_symmetry_deterministic_time"] = [
        float(value) for value in re.findall(symmetry_time, "".join(remaining))
    ]
    stages = re.findall(r"([0-9.e+-]+)d\s+\[([^\]]+)\]", presolve)
    stats["presolve_reported_stages_deterministic_time"] = sum(float(value) for value, _ in stages)
    stats["presolve_reported_stage_count"] = len(stages)
    timing = log_text.partition("Task timing")[2].partition("Search stats")[0]
    main_time = re.search(r"'main':[^\n]+\s([0-9.]+)s\s*$", timing, flags=re.M)
    stats["main_task_reported_deterministic_time"] = float(main_time[1]) if main_time else None
    stats["deterministic_time_outside_logged_presolve_stages"] = (
        response.deterministic_time - stats["presolve_reported_stages_deterministic_time"]
    )
    fingerprints = re.findall(r"model_fingerprint: (0x[0-9a-f]+)", log_text)
    require(bool(fingerprints), "solver log has no model fingerprint")
    stats["initial_fingerprint"] = fingerprints[0]
    stats["presolved_fingerprint"] = fingerprints[1] if len(fingerprints) > 1 else None
    cuts = re.search(r"'main':\s+\d+\s+[0-9']+\s+([0-9']+)\s+", log_text.split("Lp stats", 1)[-1])
    stats["lp_cuts"] = int(cuts[1].replace("'", "")) if "Lp stats" in log_text and cuts else 0
    load_probe = re.search(r"\[Probing\] deterministic_time: ([0-9.e+-]+)", log_text)
    if load_probe:
        stats["worker_load_probing_deterministic_time"] = float(load_probe[1])
    stats["hint_events"] = list(
        dict.fromkeys(
            re.sub(r" at [0-9.]+s$", "", line.strip())
            for line in log_text.splitlines()
            if line.strip().startswith(("The solution hint", "Starting subsolver"))
        )
    )
    if level == default:
        for key in ("status", "deterministic_time", "branches", "conflicts", "integer_propagations", "lp_iterations"):
            require(stats[key] == reference[key], f"failed to reproduce #569 counter {key}")
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        values = list(response.solution)
        require(len(values) == len(source.variables) and values[goal] == 882, "incomplete source witness")
        fixed_source = cp_model_pb2.CpModelProto()
        fixed_source.CopyFrom(source)
        fixed_source.ClearField("solution_hint")
        fixed_source.solution_hint.vars.extend(range(len(values)))
        fixed_source.solution_hint.values.extend(values)
        checker = cp_model.CpSolver()
        checker.parameters.num_workers = 1
        checker.parameters.fix_variables_to_their_hinted_value = True
        checker.parameters.max_deterministic_time = 2
        require(
            checker.solve(to_solver_model(fixed_source)) == cp_model.OPTIMAL, "complete witness failed source check"
        )
        with (out / f"{arm}.solution.json").open("x") as witness:
            json.dump(values, witness)
        stats["fixed_source_check"] = "OPTIMAL"
        stats["fixed_source_deterministic_time"] = checker.response_proto.deterministic_time
    print(json.dumps(stats), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("published_receipt", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--experiment", choices=("linearization", "hint"), default="linearization")
    args = parser.parse_args()
    source_bytes = read_model(args.source)
    source = cp_model_pb2.CpModelProto.FromString(source_bytes)
    metadata, _, reference = map(json.loads, args.published_receipt.read_text().splitlines())
    require(sha256(source_bytes).hexdigest() == metadata["source_sha256"], "changed original source")
    require(ortools.__version__ == metadata["ortools"], "changed OR-Tools version")
    baseline, _ = build(source_bytes, 2)
    candidate, _, _, _ = strengthen(source_bytes, baseline.SerializeToString(deterministic=True), 8)
    require(digest(candidate) == metadata["unconditioned_candidate_sha256"], "changed unconditioned candidate")
    require(
        candidate.HasField("objective")
        and not candidate.objective.domain
        and not candidate.HasField("floating_point_objective"),
        "cannot remove a restricting objective",
    )
    (goal,) = candidate.objective.vars
    candidate.ClearField("objective")
    linear(candidate, "matched_makespan_decision", [(goal, 1)], 882, 882)
    require(digest(candidate) == reference["model_sha256"], "changed conditioned candidate")
    require(
        candidate.variables == source.variables and candidate.solution_hint == source.solution_hint,
        "changed domain or hint",
    )
    require(
        list(candidate.constraints[: len(source.constraints)]) == list(source.constraints),
        "changed original constraints",
    )
    with (args.output / "model.pb").open("xb") as file:
        file.write(source_bytes)
    print(
        json.dumps(
            {
                "source_sha256": metadata["source_sha256"],
                "conditioned_sha256": digest(candidate),
                "original_variables": len(source.variables),
                "original_constraints": len(source.constraints),
                "conditioned_constraints": len(candidate.constraints),
                "source_makespan_domain": list(source.variables[goal].domain),
                "conditioned_makespan": 882,
                "deterministic_budget_per_arm": 32,
            }
        ),
        flush=True,
    )
    for level in (0,) if args.experiment == "hint" else (0, 1):
        run(candidate, source, goal, args.experiment, level, args.output, reference)


if __name__ == "__main__":
    main()
