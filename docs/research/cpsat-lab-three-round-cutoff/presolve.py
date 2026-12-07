"""Check the H53 decisions with a stop-after-presolve solver."""

import argparse
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from experiment import models
from scripts.research.cpsat_proto_ops import to_solver_model


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log-dir", type=Path, help="write one CP-SAT log per arm in this new directory")
    args = parser.parse_args()
    if args.log_dir:
        args.log_dir.mkdir()
    _, baseline, candidate, _ = models()
    for label, raw in [("baseline", baseline), ("candidate", candidate)]:
        model = to_solver_model(cp_model_pb2.CpModelProto.FromString(raw))
        solver = cp_model.CpSolver()
        params = solver.parameters
        params.num_workers = 1
        params.random_seed = 0
        params.max_deterministic_time = 4
        params.absolute_gap_limit = 0
        params.relative_gap_limit = 0
        params.mip_compute_true_objective_bound = True
        params.stop_after_presolve = True
        params.log_search_progress = True
        params.log_to_stdout = False
        log = []
        solver.log_callback = log.append
        status = solver.status_name(solver.solve(model))
        response = solver.response_proto
        if args.log_dir:
            (args.log_dir / f"{label}.log").write_text("".join(log))
        print(
            json.dumps(
                {
                    "arm": label,
                    "stop_after_presolve": True,
                    "seed": 0,
                    "status": status,
                    "dtime": response.deterministic_time,
                    "branches": response.num_branches,
                    "conflicts": response.num_conflicts,
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
