"""Compare the built-in cumulative overload checker on native H882 decisions."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
from cpsat_lab._model import load_model, snapshot, validate_budget
from endpoint import read_model, require
from global_service import build
from joint_flow import replay
from optimizer import linear
from priced_service import strengthen
from startup_compare import unique_variable

SOURCE_SHA = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
PRICED_SHA = "1132b58508ef6a363c4a868f74f481cac93f3858e8d46a2ca0a30df3f0c231cc"
CONDITIONED_SHA = "7e431703ea7f84db68467dd9228c71439fdf7cf4888f86c514fdbe196d058144"


def census(source):
    rows = {}
    for row in source.constraints:
        if not row.HasField("cumulative"):
            continue
        c = row.cumulative
        rows[row.name] = {
            "capacity": c.capacity.offset,
            "intervals": len(c.intervals),
            "optional_intervals": sum(bool(source.constraints[i].enforcement_literal) for i in c.intervals),
            "demand_histogram": dict(Counter(str(d.offset) if not d.vars else "variable" for d in c.demands)),
        }
    require(
        set(rows) == {"cumul_alu", "cumul_valu", "cumul_load", "cumul_store", "cumul_flow", "cumul_scratch"},
        "unexpected resources",
    )
    return rows


def condition(proto, goal):
    result = cp_model_pb2.CpModelProto.FromString(proto.SerializeToString(deterministic=True))
    require(
        result.HasField("objective")
        and not result.objective.domain
        and not result.HasField("floating_point_objective"),
        "unsupported objective",
    )
    result.ClearField("objective")
    linear(result, "matched_makespan_decision", [(goal, 1)], 882, 882)
    return result


def summarize_log(fragments):
    # Python callbacks may omit a trailing newline from an individual event.
    log = "\n".join(fragments)
    fingerprints = re.findall(r"model_fingerprint: (0x[0-9a-f]+)", log)
    require(bool(fingerprints), "missing model fingerprint")
    return {
        "fingerprints": fingerprints,
        "cumulative_log_lines": [line.strip() for line in log.splitlines() if "#kCumulative:" in line],
        "search_phases": [line.strip() for line in log.splitlines() if line.strip().startswith("Starting subsolver")],
    }


def solve(proto, source, goal, enabled, budget):
    data = snapshot(proto)
    model = load_model(proto)
    require(snapshot(model) == data, "loaded proto changed")
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    solver.parameters.log_search_progress = True
    solver.parameters.log_to_stdout = False
    require(not solver.parameters.use_overload_checker_in_cumulative, "default changed")
    if enabled:
        solver.parameters.use_overload_checker_in_cumulative = True
    logs = []
    solver.log_callback = logs.append
    status = solver.solve(model)
    require(status != cp_model.MODEL_INVALID, solver.response_proto.solution_info)
    response = solver.response_proto
    report = {
        "model_sha256": sha256(data).hexdigest(),
        "overload_checker": enabled,
        "parameters": str(solver.parameters),
        "status": solver.status_name(status),
        "deterministic_budget": budget,
        "deterministic_time": response.deterministic_time,
        "wall_time": response.wall_time,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
        "binary_propagations": response.num_binary_propagations,
        "integer_propagations": response.num_integer_propagations,
        "lp_iterations": response.num_lp_iterations,
        "restarts": response.num_restarts,
        **summarize_log(logs),
    }
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        values = list(response.solution)
        verified = replay(source, values)
        require(values[goal] == 882 and not verified["violations"], "source assignment failed replay")
        report["source_replay"] = verified
        report["solution"] = values
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--budget", type=float, default=4)
    args = parser.parse_args()
    validate_budget(args.budget)
    args.out.mkdir(parents=True, exist_ok=False)
    raw = read_model(Path(__file__).parent / "native-control.pb.gz")
    require(sha256(raw).hexdigest() == SOURCE_SHA and ortools.__version__ == "9.15.6755", "source or version mismatch")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    goal = unique_variable(source, "makespan")
    two, proof = build(raw, 2)
    three, priced, _, _ = strengthen(raw, two.SerializeToString(deterministic=True), 8)
    require(sha256(three.SerializeToString(deterministic=True)).hexdigest() == PRICED_SHA, "priced model changed")
    original = condition(source, goal)
    stronger = condition(three, goal)
    require(sha256(snapshot(stronger)).hexdigest() == CONDITIONED_SHA, "H882 priced model changed")
    require(original.variables == source.variables == stronger.variables, "source domains changed")
    require(original.solution_hint == source.solution_hint == stronger.solution_hint, "source hint changed")
    require(list(original.constraints[:-1]) == list(source.constraints), "original source constraints changed")
    require(
        list(stronger.constraints[: len(source.constraints)]) == list(source.constraints),
        "strengthened source prefix changed",
    )
    result = {
        "source_sha256": SOURCE_SHA,
        "ortools_version": ortools.__version__,
        "resource_census": census(source),
        "construction_proof_deterministic_time": proof["launch_proof_deterministic_time"]
        + priced["startup"]["deterministic_time"],
        "source_makespan_domain": list(source.variables[goal].domain),
        "common_condition": "makespan == 882",
        "models": {},
    }
    for name, proto in (("original", original), ("priced", stronger)):
        arms = []
        for enabled in (False, True):
            report = solve(proto, source, goal, enabled, args.budget)
            arms.append(report)
            arm_name = f"{name}-{'enabled' if enabled else 'default'}.json"
            with (args.out / arm_name).open("x") as f:
                json.dump(report, f, indent=2)
                f.write("\n")
            print(json.dumps({"formulation": name, **report}), flush=True)
        require(arms[0]["model_sha256"] == arms[1]["model_sha256"], "model differs between flags")
        result["models"][name] = arms
    with (args.out / "receipt.json").open("x") as f:
        json.dump(result, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
