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

raw = gzip.decompress((Path(__file__).parent / "source.pb.gz").read_bytes())
assert hashlib.sha256(raw).hexdigest() == "bf81aeb99714e6f6367d2ba326a7f83079e3b78beff29257b252249983a6f05b"
source = cp_model_pb2.CpModelProto.FromString(raw)
candidate = cp_model_pb2.CpModelProto.FromString(raw)
booleans = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
counts = add_choice_lags(candidate, booleans)
assert counts == {"guarded": 8, "unconditional": 80}
assert len(candidate.constraints) == len(source.constraints) + 248
assert source.variables == candidate.variables
assert list(source.constraints) == list(candidate.constraints[: len(source.constraints)])
assert source.objective == candidate.objective and source.solution_hint == candidate.solution_hint
print(json.dumps(compare_proof_effort(raw, candidate, deterministic_budget=6), indent=2))
