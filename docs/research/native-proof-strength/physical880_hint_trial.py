"""Compare unhinted and physical-clock guidance on the native H882 model."""

import argparse
import json
from hashlib import sha256
from math import isfinite
from pathlib import Path

from endpoint import objective_cap, read_model, require
from global_service import geometry
from joint_flow import active, hint_values, in_domain, replay
from optimizer import MAX, linear
from ortools import __version__ as ortools_version
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
from prefix import task_list

from scripts.research.cpsat_proto_ops import to_solver_model
from scripts.research.solver_budget import budget_stop

HERE = Path(__file__).parent
SOURCE_SHA = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
TWO_ROW_MODEL_SHA = "402f122fb34bb4265325059e72d8b5540af86cd4affa47e6def7d10c14e858d6"
CLOCK_HINT_SHA = "d09bfedc2f06eebc3df43a022d1e2d340d716d3505f779d1bfa91beeedfa7ce5"
HORIZON = 882
BACKSTOP = 600


def digest(model):
    return sha256(model.SerializeToString(deterministic=True)).hexdigest()


def common_model(raw):
    certificate = json.loads((HERE / "global-service-certificate.json").read_bytes())
    require(
        sha256(raw).hexdigest() == SOURCE_SHA == certificate["source_sha256"],
        "source export changed",
    )
    model = cp_model_pb2.CpModelProto.FromString(raw)
    goal, shifts, optional, _, _ = geometry(raw)
    bits = sorted(optional)
    linear(
        model,
        "relative_global_arithmetic_service",
        [(goal, 60), *((i, -8) for i in bits)],
        certificate["arithmetic_rhs"],
        MAX,
    )
    linear(
        model,
        "relative_global_vector_service",
        [(goal, 6), (shifts, 1), *((i, -1) for i in bits)],
        certificate["vector_rhs"],
        MAX,
    )
    require(
        digest(model) == TWO_ROW_MODEL_SHA == certificate["candidate_sha256"],
        "common two-row model does not match the pinned export",
    )
    all_original_rows = len(model.constraints)
    values = hint_values(model)
    eligible = {clock for _, clock, guard in task_list(model) if guard is None or active([guard], values)}
    objective_cap(model, HORIZON)
    model.ClearField("solution_hint")
    require(
        len(model.constraints) == all_original_rows + 1,
        "unexpected cutoff representation",
    )
    return model, eligible


def run(model, arm, budget, path):
    solver = cp_model.CpSolver()
    params = solver.parameters
    params.num_workers = 1
    params.random_seed = 0
    params.interleave_search = True
    params.cp_model_probing_level = 2
    params.linearization_level = 2
    params.max_deterministic_time = budget
    params.max_time_in_seconds = BACKSTOP
    params.log_search_progress = True
    params.log_to_stdout = False
    params.hint_conflict_limit = 1
    hint_log = []

    def log(message):
        if "hint" in message.casefold():
            hint_log.append(message.strip())

    solver.log_callback = log
    status = solver.solve(to_solver_model(model))
    response = solver.response_proto
    require(status != cp_model.MODEL_INVALID, response.solution_info)
    result = solver.status_name(status)
    witness = None
    if response.solution:
        values = list(response.solution)
        require(
            not replay(model, values)["violations"],
            "native H882 candidate rejected by full source replay",
        )
        witness = json.dumps(values, separators=(",", ":")).encode()
        with (path / f"{arm}-witness.json").open("xb") as out:
            out.write(witness)
    return {
        "arm": arm,
        "status": result,
        "solver_lower_bound": response.best_objective_bound,
        "witness_makespan": response.objective_value if witness is not None else None,
        "witness_sha256": sha256(witness).hexdigest() if witness is not None else None,
        "model_sha256": digest(model),
        "requested_deterministic_time": budget,
        "consumed_deterministic_time": response.deterministic_time,
        "stopped_on": budget_stop(result, response.deterministic_time, budget, response.wall_time, BACKSTOP),
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
        "lp_iterations": response.num_lp_iterations,
        "integer_propagations": response.num_integer_propagations,
        "hint_log": hint_log,
        "parameters": str(params),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hint", type=Path)
    parser.add_argument("output_dir", type=Path, help="new directory for any checked full-model witnesses")
    parser.add_argument("--source", type=Path, default=HERE / "native-control.pb.gz")
    parser.add_argument("--budget", type=float, default=16)
    args = parser.parse_args()
    require(args.budget > 0 and isfinite(args.budget), "expected a finite positive budget")
    hint = read_model(args.hint)
    require(sha256(hint).hexdigest() == CLOCK_HINT_SHA, "clock hint differs from the checked lineage artifact")
    source = read_model(args.source)
    model, eligible = common_model(source)
    data = json.loads(hint)
    require(
        data["source_sha256"] == SOURCE_SHA and data["horizon"] == HORIZON,
        "hint source or cutoff differs",
    )
    dates = dict(data["hint"])
    require(
        len(dates) == len(data["hint"]) == 10177 and dates.keys() <= eligible,
        "invalid original clock hint mask",
    )
    require(
        all(
            type(value) is int and 0 <= value < HORIZON and in_domain(value, model.variables[clock].domain)
            for clock, value in dates.items()
        ),
        "hint date outside original model",
    )
    augmented = cp_model_pb2.CpModelProto()
    augmented.CopyFrom(model)
    augmented.solution_hint.vars.extend(dates)
    augmented.solution_hint.values.extend(dates.values())
    args.output_dir.mkdir()
    print(
        json.dumps(
            {
                "source_sha256": SOURCE_SHA,
                "common_model_sha256": digest(model),
                "cutoff": HORIZON,
                "source_bound_hint_sha256": sha256(hint).hexdigest(),
                "hinted_clock_count": len(dates),
                "ortools": ortools_version,
            }
        ),
        flush=True,
    )
    for arm, proto in (("no_hint", model), ("physical_880_clock_hint", augmented)):
        print(json.dumps(run(proto, arm, args.budget, args.output_dir)), flush=True)


if __name__ == "__main__":
    main()
