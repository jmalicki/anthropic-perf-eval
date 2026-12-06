"""Re-run the recorded unrestricted 4d pair; requires the shared solver slot."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from expanded_floor import build, require
from optimizer import MAX, linear
from scripts.research.cpsat_proto_ops import to_solver_model

HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--floor", choices=("881", "882"), default="882")
    parser.add_argument("--include-control", action="store_true", help="also rerun the archived control")
    args = parser.parse_args()
    receipt_path = "matched-882-d4.json" if args.floor == "882" else "matched-floor-d4.json"
    receipt = json.loads((HERE / receipt_path).read_bytes())
    require(ortools.__version__ == receipt["ortools"], "OR-Tools version differs")
    raw = gzip.decompress((HERE / "model.pb.gz").read_bytes())
    if args.floor == "882":
        import expanded_modes
        from expanded_setup_recovery import proof

        expanded_modes.main()
        proof(
            raw, json.loads((HERE / "proof.json").read_bytes()), json.loads((HERE / "combined-proof.json").read_bytes())
        )
        proto = cp_model_pb2.CpModelProto.FromString(raw)
        linear(proto, "expanded_weighted_core_floor_882", [(proto.objective.vars[0], 1)], 882, MAX)
        candidate = proto.SerializeToString(deterministic=True)
    else:
        candidate, _ = build(raw, json.loads((HERE / "launch.json").read_bytes()))
    arms = [("with_floor", candidate)]
    if args.include_control:
        arms.insert(0, ("control", raw))
    for label, data in arms:
        expected = receipt[label]
        require(
            hashlib.sha256(data).hexdigest() == receipt["source_sha256" if label == "control" else "candidate_sha256"],
            "model digest differs",
        )
        model = to_solver_model(cp_model_pb2.CpModelProto.FromString(data))
        solver = cp_model.CpSolver()
        solver.parameters.parse_text_format(expected["params"])
        require(str(solver.parameters) == expected["params"], "parameters differ")
        status = solver.solve(model)
        response = solver.response_proto
        print(
            json.dumps(
                {
                    "arm": label,
                    "status": solver.status_name(status),
                    "objective": response.objective_value,
                    "bound": response.best_objective_bound,
                    "deterministic_time": response.deterministic_time,
                    "branches": response.num_branches,
                    "conflicts": response.num_conflicts,
                },
                sort_keys=True,
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
