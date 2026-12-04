"""Measure the cost of coarse resource buckets on the archived reduced compiler export."""

import gzip
import hashlib
import json
from pathlib import Path
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
from scripts.research.coarse_issue_buckets import add_buckets
from scripts.research.cpsat_proto_ops import to_solver_model


def main():
    raw = gzip.decompress(Path("docs/research/cpsat-lab-reduced/native-model.pb.gz").read_bytes())
    solution = json.loads(
        gzip.decompress(Path("docs/research/cpsat-lab-reduced/native-97.solution.json.gz").read_bytes())
    )
    print("source", hashlib.sha256(raw).hexdigest(), "assignment", len(solution), flush=True)
    for arm in ("control", "buckets"):
        proto = cp_model_pb2.CpModelProto.FromString(raw)
        stats = add_buckets(proto, 8, 96) if arm == "buckets" else {}
        proto.ClearField("solution_hint")
        proto.solution_hint.vars.extend(range(len(solution)))
        proto.solution_hint.values.extend(solution)
        makespan = next(i for i, v in enumerate(proto.variables) if v.name == "makespan")
        for mode in ["witness", "target"] if arm == "buckets" else ["target"]:
            probe = cp_model_pb2.CpModelProto()
            probe.CopyFrom(proto)
            row = probe.constraints.add().linear
            row.vars.append(makespan)
            row.coeffs.append(1)
            row.domain.extend([-(1 << 63), 97 if mode == "witness" else 96])
            if mode == "witness":
                for i, v in enumerate(solution):
                    row = probe.constraints.add().linear
                    row.vars.append(i)
                    row.coeffs.append(1)
                    row.domain.extend([v, v])
            model = to_solver_model(probe)
            error = model.validate()
            if error:
                raise ValueError(error)
            solver = cp_model.CpSolver()
            solver.parameters.num_workers = 1
            solver.parameters.random_seed = 0
            solver.parameters.interleave_search = True
            solver.parameters.randomize_search = True
            solver.parameters.linearization_level = 2
            solver.parameters.cp_model_probing_level = 2
            solver.parameters.max_deterministic_time = 2
            solver.parameters.max_time_in_seconds = 600
            status = solver.status_name(solver.solve(model))
            response = solver.response_proto
            print(
                json.dumps(
                    {
                        "arm": arm,
                        "mode": mode,
                        "stats": stats,
                        "status": status,
                        "raw_bound": response.best_objective_bound,
                        "objective": response.objective_value if status in ("OPTIMAL", "FEASIBLE") else None,
                        "deterministic_time": response.deterministic_time,
                        "branches": response.num_branches,
                        "conflicts": response.num_conflicts,
                        "wall_seconds": response.wall_time,
                        "budget": 2,
                        "backstop": 600,
                    }
                ),
                flush=True,
            )


if __name__ == "__main__":
    main()
