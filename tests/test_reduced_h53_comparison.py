"""The cutoff comparison preserves the original objective and encoding choices."""

import importlib.util
from pathlib import Path

from ortools.sat import cp_model_pb2

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "docs/research/cpsat-lab-three-round-cutoff/experiment.py"
spec = importlib.util.spec_from_file_location("h53_experiment", SCRIPT)
experiment = importlib.util.module_from_spec(spec)
spec.loader.exec_module(experiment)


def test_models_differ_only_by_proved_rows_and_share_cap():
    raw, base_bytes, candidate_bytes, stats = experiment.models()
    source = cp_model_pb2.CpModelProto.FromString(raw)
    baseline = cp_model_pb2.CpModelProto.FromString(base_bytes)
    candidate = cp_model_pb2.CpModelProto.FromString(candidate_bytes)
    n = len(source.constraints)
    assert baseline.objective == source.objective == candidate.objective
    assert list(baseline.variables) == list(source.variables) == list(candidate.variables)
    assert not baseline.HasField("solution_hint") and not candidate.HasField("solution_hint")
    assert list(baseline.constraints[:n]) == list(source.constraints)
    assert list(candidate.constraints[: n + 1]) == list(baseline.constraints)
    assert baseline.constraints[-1].linear.domain[-1] == 53
    assert stats == {"source_unguarded": 40, "source_guarded": 4, "added": 88}
    assert len(candidate.constraints) == len(baseline.constraints) + 88
