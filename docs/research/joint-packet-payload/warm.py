"""Warm the unrestricted native source with its checked full bank assignment."""

import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from scripts.research.cpsat_proto_ops import solve


def run(path):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != "e3ba517411c38491889f23f658180ad334814a5d51f7f20adf5eb2db8228eae5":
        raise ValueError("expected the pinned one-site native model")
    model = cp_model_pb2.CpModelProto.FromString(raw)
    packed = Path(__file__).with_name("887-assignment.json.gz")
    values = json.loads(gzip.decompress(packed.read_bytes()))
    if len(values) != len(model.variables):
        raise ValueError("incomplete bank assignment")
    model.ClearField("solution_hint")
    model.solution_hint.vars.extend(range(len(values)))
    model.solution_hint.values.extend(values)
    status, objective, bound, response, _ = solve(
        model, dtime=2, workers=1, params={"random_seed": 0, "randomize_search": True, "linearization_level": 2}
    )
    selected = [
        v.name
        for i, v in enumerate(model.variables)
        if v.name in {"alt_0_0", "alt_0_1", "alt_0_2"} and response.solution and response.solution[i]
    ]
    return dict(status=status, cycles=objective, bound=bound, selected=selected, dtime=response.deterministic_time)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    print(json.dumps(run(parser.parse_args().source), indent=2))
