"""Run the archived VALU ablation inside the project's solver lease."""

from argparse import ArgumentParser
import gzip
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
    with gzip.open(Path(__file__).with_name("receipt.json.gz"), "rt") as source:
        receipt = json.load(source)
    if digest != receipt["valu_ablation"]["projection_sha256"]:
        raise ValueError("unexpected VALU ablation model")
    solver = cp_model.CpSolver()
    params = solver.parameters
    params.num_workers = 1
    params.random_seed = 0
    params.max_deterministic_time = 1.5
    params.max_time_in_seconds = 100
    params.linearization_level = 2
    status = solver.solve(load_model(pb.CpModelProto.FromString(data)))
    print(
        json.dumps(
            {
                "projection_sha256": digest,
                "status": solver.status_name(status),
                "deterministic_time": solver.response_proto.deterministic_time,
                "branches": solver.num_branches,
                "conflicts": solver.num_conflicts,
            }
        )
    )


if __name__ == "__main__":
    main()
