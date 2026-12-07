"""Run the measured terminal projection inside the project's solver lease."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path

from cpsat_lab._model import load_model
from ortools.sat import cp_model_pb2 as pb
from ortools.sat.python import cp_model


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    args = parser.parse_args()
    data = args.model.read_bytes()
    digest = sha256(data).hexdigest()
    receipt = json.loads(Path(__file__).with_name("receipt.json").read_text())
    if digest != receipt["cutoff_run"]["projection_sha"]:
        raise ValueError("unexpected terminal model digest")
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = 1.5
    solver.parameters.max_time_in_seconds = 100
    solver.parameters.linearization_level = 2
    status = solver.solve(load_model(pb.CpModelProto.FromString(data)))
    print(
        json.dumps(
            {
                "projection_sha": digest,
                "status": solver.status_name(status),
                "deterministic_time": solver.response_proto.deterministic_time,
                "branches": solver.num_branches,
                "conflicts": solver.num_conflicts,
            }
        )
    )


if __name__ == "__main__":
    main()
