"""Compare proof effort at H<=53 with native objective and encodings intact."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path
import sys

from ortools.sat import cp_model_pb2

STUDY = Path(__file__).resolve().parents[1] / "cpsat-lab-three-round"
sys.path.insert(0, str(STUDY))
from ternary import add_mode_precedences  # noqa: E402


def models():
    raw = gzip.decompress((STUDY / "native-model.pb.gz").read_bytes())
    original = cp_model_pb2.CpModelProto.FromString(raw)
    if len(original.objective.vars) != 1 or list(original.objective.coeffs) != [1]:
        raise ValueError("expected makespan minimization")
    index = original.objective.vars[0]
    if original.variables[index].name != "makespan":
        raise ValueError("unexpected objective variable")
    original.ClearField("solution_hint")
    row = original.constraints.add(name="target_makespan_at_most_53").linear
    row.vars.append(index)
    row.coeffs.append(1)
    row.domain.extend([-(1 << 63), 53])
    baseline = original.SerializeToString(deterministic=True)
    candidate = cp_model_pb2.CpModelProto.FromString(baseline)
    stats = add_mode_precedences(candidate)
    return raw, baseline, candidate.SerializeToString(deterministic=True), stats


def main():
    from cpsat_lab import compare_proof_effort

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    raw, baseline, candidate, stats = models()
    result = compare_proof_effort(baseline, candidate, random_seed=args.seed, deterministic_budget=4)
    print(
        json.dumps(
            {
                "native_sha256": hashlib.sha256(raw).hexdigest(),
                "horizon": 53,
                "hints_cleared": True,
                "rows": stats,
                "comparison": result,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
