"""Compare native optimization with the original objective and complete hint."""

import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from endpoint import read_model, require
from scripts.research.cpsat_incumbent_neighborhood import hint_values
from scripts.research.cpsat_schedule_crossover import makespan_objective, verify_assignment


def verified_inputs(baseline, candidate, receipt):
    original = cp_model_pb2.CpModelProto.FromString(baseline)
    strengthened = cp_model_pb2.CpModelProto.FromString(candidate)
    metadata = {}
    for arm, raw, model, expected in (
        ("baseline", baseline, original, receipt["source_sha256"]),
        ("candidate", candidate, strengthened, receipt["candidate_sha256"]),
    ):
        digest = sha256(raw).hexdigest()
        require(digest == expected, f"{arm} model digest mismatch")
        require(
            model.HasField("objective") and not model.HasField("floating_point_objective"),
            f"{arm} has no integer objective",
        )
        require(model.HasField("solution_hint"), f"{arm} has no solution hint")
        metadata[arm] = {
            "sha256": digest,
            "objective_sha256": sha256(model.objective.SerializeToString()).hexdigest(),
            "hint_sha256": sha256(model.solution_hint.SerializeToString()).hexdigest(),
        }
    require(original.objective == strengthened.objective, "candidate objective differs from baseline")
    require(original.solution_hint == strengthened.solution_hint, "candidate solution hint differs from baseline")
    hint = hint_values(original)
    require(all(value is not None for value in hint), "baseline hint is incomplete")
    return original, strengthened, metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--witness-directory", type=Path)
    args = parser.parse_args()
    receipt = json.loads(Path(__file__).with_name("full-static.json").read_bytes())
    original, strengthened, metadata = verified_inputs(read_model(args.source), read_model(args.candidate), receipt)
    goal = makespan_objective(original)
    hint_makespan = hint_values(original)[goal]
    for arm, proto in (("baseline", original), ("candidate", strengthened)):
        model = cp_model.CpModel()
        require(model.proto.parse_text_format(str(proto)), "invalid model proto")
        solver = cp_model.CpSolver()
        p = solver.parameters
        p.num_workers = 1
        p.random_seed = 0
        p.max_deterministic_time = 8
        p.absolute_gap_limit = 0
        p.relative_gap_limit = 0
        p.mip_compute_true_objective_bound = True
        status = solver.status_name(solver.solve(model))
        result = solver.response_proto
        assignment = list(result.solution)
        if assignment:
            verify_assignment(original, assignment)
            objective = assignment[goal]
            if objective < hint_makespan and args.witness_directory:
                path = args.witness_directory / f"native-load-{arm}-{objective}.json.gz"
                with path.open("xb") as output:
                    output.write(gzip.compress(json.dumps(assignment).encode()))
        else:
            objective = None
        print(
            json.dumps(
                {
                    "arm": arm,
                    **metadata[arm],
                    "status": status,
                    "incumbent": objective,
                    "bound": result.best_objective_bound,
                    "dtime": result.deterministic_time,
                    "branches": result.num_branches,
                    "conflicts": result.num_conflicts,
                    "integer_propagations": result.num_integer_propagations,
                    "lp_iterations": result.num_lp_iterations,
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
