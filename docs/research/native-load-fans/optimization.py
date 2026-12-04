"""Compare native optimization with the original objective and complete hint."""

import argparse
import gzip
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from endpoint import read_model, require
from scripts.research.cpsat_incumbent_neighborhood import hint_values
from scripts.research.cpsat_schedule_crossover import makespan_objective, verify_assignment


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--witness-directory", type=Path)
    args = parser.parse_args()
    baseline = read_model(args.source)
    original = cp_model_pb2.CpModelProto.FromString(baseline)
    goal = makespan_objective(original)
    hint_makespan = hint_values(original)[goal]
    for arm, data in [("baseline", baseline), ("candidate", read_model(args.candidate))]:
        model = cp_model.CpModel()
        require(model.proto.parse_text_format(str(cp_model_pb2.CpModelProto.FromString(data))), "invalid model proto")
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
