"""Check a new service floor on the original makespan objective."""

import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from floor import derive
from joint_flow import replay
from scripts.research.cpsat_proto_ops import solve


def compare(raw, witness, target, budget, *, partition=False):
    if partition:
        from choice_service import case_floors

        proof = case_floors(raw, target, budget)
    else:
        proof = derive(raw, target, budget)
    if not proof["excludes_horizon"]:
        raise ValueError("the source cutoff is still open")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    if replay(source, witness)["violations"]:
        raise ValueError("complete hint fails the native source")
    source.ClearField("solution_hint")
    source.solution_hint.vars.extend(range(len(witness)))
    source.solution_hint.values.extend(witness)
    tightened = cp_model_pb2.CpModelProto()
    tightened.CopyFrom(source)
    cut = tightened.constraints.add(name="guarded_endpoint_service_floor").linear
    cut.vars.append(source.objective.vars[0])
    cut.coeffs.append(1)
    cut.domain.extend([target + 1, (1 << 63) - 1])
    if replay(tightened, witness)["violations"]:
        raise ValueError("service row excludes the checked source hint")
    outcomes = {}
    for label, model in (("source", source), ("strengthened", tightened)):
        status, objective, bound, response, _ = solve(
            model,
            dtime=budget,
            workers=1,
            params={"random_seed": 0, "randomize_search": True, "linearization_level": 2},
        )
        assignment = list(response.solution)
        if assignment and replay(model, assignment)["violations"]:
            raise ValueError("returned schedule fails the full native rows")
        outcomes[label] = {
            "status": status,
            "objective": objective,
            "bound": bound,
            "deterministic_time": response.deterministic_time,
            "identical_to_checked_hint": assignment == witness,
        }
    return {
        "source_sha256": sha256(raw).hexdigest(),
        "service_proof": proof,
        "requested_units": budget,
        "compared": outcomes,
    }


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("source", type=Path)
    args.add_argument("hint", type=Path)
    args.add_argument("--target", type=int, required=True)
    args.add_argument("--budget", type=float, default=2)
    args.add_argument("--partition", action="store_true", help="prove the cutoff in every implementation arm")
    p = args.parse_args()
    raw = p.source.read_bytes()
    packed = p.hint.read_bytes()
    hint = json.loads(gzip.decompress(packed) if p.hint.suffix == ".gz" else packed)
    print(json.dumps(compare(raw, hint, p.target, p.budget, partition=p.partition), indent=2))
