"""Run the original native cutoff search parameters on the checked strengthened export."""

import argparse
import hashlib
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from scripts.research.cpsat_proto_ops import to_solver_model


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("certificate", type=Path)
    args = parser.parse_args()
    cert = json.loads(args.certificate.read_bytes())
    raw = args.model.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if cert["cut_model_sha256"] != digest:
        raise ValueError("cut model digest mismatch")
    model = to_solver_model(cp_model_pb2.CpModelProto.FromString(raw))
    if error := model.validate():
        raise ValueError(error)
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 0
    p.randomize_search = True
    p.interleave_search = True
    p.linearization_level = 2
    p.cp_model_probing_level = 2
    p.max_deterministic_time = 16
    p.max_time_in_seconds = 1200
    status = solver.solve(model)
    r = solver.response_proto
    print(
        json.dumps(
            dict(
                source_sha256=cert["source_sha256"],
                model_sha256=digest,
                status=solver.status_name(status),
                bound=r.best_objective_bound,
                objective=r.objective_value if status in (cp_model.FEASIBLE, cp_model.OPTIMAL) else None,
                branches=r.num_branches,
                conflicts=r.num_conflicts,
                deterministic_time=r.deterministic_time,
                lp_iterations=r.num_lp_iterations,
                integer_propagations=r.num_integer_propagations,
                deterministic_budget=p.max_deterministic_time,
            ),
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
