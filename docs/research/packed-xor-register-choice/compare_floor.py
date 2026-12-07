"""Check the native XOR assignment and price a source-derived arithmetic floor."""

import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from native_interval_work import add_proof_rows, derive
from joint_flow import replay
from scripts.research.cpsat_proto_ops import solve


def compare(source_path, assignment_path, horizon):
    raw = source_path.read_bytes()
    witness_bytes = assignment_path.read_bytes()
    if assignment_path.suffix == ".gz":
        witness_bytes = gzip.decompress(witness_bytes)
    witness = json.loads(witness_bytes)
    source = cp_model_pb2.CpModelProto.FromString(raw)
    if len(witness) != len(source.variables) or replay(source, witness)["violations"]:
        raise ValueError("the assignment must satisfy every original variable and constraint")
    proof = derive(raw, horizon, 3, 2, 2.0)
    if not proof["excludes"]:
        raise ValueError("the endpoint service proof leaves this horizon open")
    tight = cp_model_pb2.CpModelProto.FromString(raw)
    add_proof_rows(tight, raw, proof)
    results = []
    for name, model in (("source", source), ("floor", tight)):
        if replay(model, witness)["violations"]:
            raise ValueError("the source-derived floor excludes the checked assignment")
        model.ClearField("solution_hint")
        model.solution_hint.vars.extend(range(len(witness)))
        model.solution_hint.values.extend(witness)
        status, incumbent, bound, response, _ = solve(
            model,
            dtime=2,
            workers=1,
            params={"random_seed": 0, "randomize_search": True, "linearization_level": 2, "cp_model_probing_level": 2},
        )
        values = list(response.solution)
        if values and (replay(model, values)["violations"] or replay(source, values)["violations"]):
            raise ValueError("infeasible returned incumbent")
        results.append(
            dict(
                arm=name,
                status=status,
                incumbent=incumbent,
                bound=bound,
                deterministic_time=response.deterministic_time,
                same_assignment=values == witness,
            )
        )
    return dict(
        source_sha256=sha256(raw).hexdigest(),
        variables=len(witness),
        rows=len(source.constraints),
        horizon=horizon,
        capacity=proof["capacity"],
        compulsory=proof["compulsory"],
        results=results,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("assignment", type=Path)
    parser.add_argument("horizon", type=int)
    args = parser.parse_args()
    print(json.dumps(compare(args.source, args.assignment, args.horizon), indent=2))
