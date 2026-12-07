"""Test the five-round B32 optimum on the original native CP-SAT export."""

import argparse
import gzip
from hashlib import sha256
import json
import math
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from endpoint import objective_cap, read_model, require
from joint_flow import replay
from scripts.research.cpsat_proto_ops import to_solver_model
from scripts.research.cpsat_schedule_crossover import makespan_objective

HERE = Path(__file__).resolve().parent
SOURCE_SHA = "31bcaec9d6c5e9a5aa1aa1503ed7e790d4160528a0addb99c9af8d5781bb1608"
WITNESS_SHA = "4fc1f9f9b6d310eda263d545878fae2a5e1fe7e0419eb28a4c10181a5d3c2b94"


class Incumbents(cp_model.CpSolverSolutionCallback):
    def __init__(self):
        super().__init__()
        self.solutions = []

    def on_solution_callback(self):
        self.solutions.append([self.objective_value, self.best_objective_bound, self.deterministic_time])


def solve(query, proto, source, goal, budget):
    model = to_solver_model(proto)
    require(not (error := model.validate()), error)
    solver = cp_model.CpSolver()
    parameters = solver.parameters
    parameters.num_workers = 1
    parameters.random_seed = 0
    parameters.interleave_search = True
    parameters.randomize_search = True
    parameters.linearization_level = 2
    parameters.cp_model_probing_level = 2
    parameters.max_deterministic_time = budget
    bounds = []
    solver.best_bound_callback = bounds.append
    capture = Incumbents()
    status = solver.status_name(solver.solve(model, capture))
    response = solver.response_proto
    require(status != "MODEL_INVALID", response.solution_info)
    feasible = status in ("OPTIMAL", "FEASIBLE")
    incumbent = response.objective_value if feasible else None
    if feasible:
        values = list(response.solution)
        require(values[goal] == incumbent and not replay(source, values)["violations"], "answer failed source replay")
    return {
        "query": query,
        "model_sha256": sha256(proto.SerializeToString(deterministic=True)).hexdigest(),
        "variables": len(proto.variables),
        "constraints": len(proto.constraints),
        "hint_coordinates": len(proto.solution_hint.vars),
        "status": status,
        "objective": incumbent,
        "bound": response.best_objective_bound
        if feasible
        else (bounds[-1] if status == "UNKNOWN" and bounds else None),
        "original_replay": feasible,
        "deterministic_time": response.deterministic_time,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
        "lp_iterations": response.num_lp_iterations,
        "bound_updates": bounds,
        "incumbent_updates": capture.solutions,
        "parameters": str(parameters),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=HERE.parent / "cpsat-lab-reduced/native-model.pb.gz")
    parser.add_argument("--witness", type=Path, default=HERE / "optional-pair-native-witness/witness.json.gz")
    parser.add_argument("--budget", type=float, default=8)
    args = parser.parse_args()
    require(math.isfinite(args.budget) and args.budget > 0, "expected a positive deterministic budget")
    raw = read_model(args.source)
    packed_witness = args.witness.read_bytes()
    require(
        sha256(raw).hexdigest() == SOURCE_SHA and sha256(packed_witness).hexdigest() == WITNESS_SHA,
        "source or witness digest differs",
    )
    source = cp_model_pb2.CpModelProto.FromString(raw)
    goal = makespan_objective(source)
    witness = json.loads(gzip.decompress(packed_witness))
    assignment = witness["assignment"]
    require(
        witness["source_sha256"] == SOURCE_SHA
        and witness["objective"] == assignment[goal] == 79
        and not replay(source, assignment)["violations"],
        "79-cycle assignment failed original-source replay",
    )
    print(
        json.dumps(
            {
                "source_sha256": SOURCE_SHA,
                "compressed_witness_sha256": WITNESS_SHA,
                "ortools": ortools.__version__,
                "budget_per_query": args.budget,
            }
        ),
        flush=True,
    )

    decision = cp_model_pb2.CpModelProto()
    decision.CopyFrom(source)
    require(objective_cap(decision, 78) == goal, "cutoff changed the objective clock")
    print(json.dumps(solve("original_with_makespan_at_most_78", decision, source, goal, args.budget)), flush=True)

    hinted = cp_model_pb2.CpModelProto()
    hinted.CopyFrom(source)
    hinted.ClearField("solution_hint")
    hinted.solution_hint.vars.extend(range(len(assignment)))
    hinted.solution_hint.values.extend(assignment)
    print(json.dumps(solve("original_uncapped_with_79_hint", hinted, source, goal, args.budget)), flush=True)


if __name__ == "__main__":
    main()
