"""Compare the unchanged reduced compiler model with its implied choice-clock rows."""

import gzip
import hashlib
import json
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(root / "docs/research/native-proof-strength"), str(root / "packages/cpsat_lab")]
from choice_lags import add_choice_lags
from cpsat_lab import compare_proof_effort
from ortools.sat import cp_model_pb2

SOURCE_SHA = "bf81aeb99714e6f6367d2ba326a7f83079e3b78beff29257b252249983a6f05b"


def prepare(raw):
    if hashlib.sha256(raw).hexdigest() != SOURCE_SHA:
        raise ValueError("reduced compiler source digest mismatch")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    candidate = cp_model_pb2.CpModelProto.FromString(raw)
    booleans = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
    counts = add_choice_lags(candidate, booleans)
    if counts != {"guarded": 8, "unconditional": 80} or len(candidate.constraints) != len(source.constraints) + 248:
        raise ValueError("unexpected source choice-clock projections")
    if source.variables != candidate.variables or list(source.constraints) != list(
        candidate.constraints[: len(source.constraints)]
    ):
        raise ValueError("candidate changed source variables or constraints")
    if source.objective != candidate.objective or source.solution_hint != candidate.solution_hint:
        raise ValueError("candidate changed source objective or hint")
    return candidate


def main():
    raw = gzip.decompress((Path(__file__).parent / "source.pb.gz").read_bytes())
    print(json.dumps(compare_proof_effort(raw, prepare(raw), deterministic_budget=6), indent=2))


if __name__ == "__main__":
    main()
