"""Structural checks for the native 883 startup neighborhood."""

import gzip
import importlib.util
from pathlib import Path

from ortools.sat import cp_model_pb2

import pytest

# Replays archived research inputs (docs/research); deep tier (CLAUDE.md, test tiers).
pytestmark = pytest.mark.deep

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "docs/research/native-startup-primal/study.py"
spec = importlib.util.spec_from_file_location("startup_primal", SCRIPT)
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)


def test_original_hint_defines_the_full_model_and_prefix_baseline():
    raw = gzip.decompress((ROOT / "docs/research/native-proof-strength/native-control.pb.gz").read_bytes())
    source, model, hint, work, metadata = study.build(raw, boundary=34, width=14)
    assert source == cp_model_pb2.CpModelProto.FromString(raw)
    assert metadata["source_variables"] == len(source.variables) == 71133
    assert metadata["prefix"]["hinted_lanes"] == 638
    assert metadata["hint_counts"]["core_alu"] == 86
    assert metadata["hint_counts"]["core_valu"] == 69
    assert 0 < metadata["free_original_variables"] < len(source.variables)
    assert metadata["calendar"]["resource_intervals_removed"] > 0
    assert len(model.solution_hint.vars) == len(set(model.solution_hint.vars)) == len(model.variables)
    assert list(model.objective.vars) == [work]
    assert list(model.objective.coeffs) == [-1]
    assert model.objective.scaling_factor == -1
    goal = next(i for i, v in enumerate(source.variables) if v.name == "makespan")
    for name in ("c7132", "c7133"):
        index = next(i for i, v in enumerate(source.variables) if v.name == name)
        assert hint[index] >= 34
        assert list(model.variables[index].domain) == list(source.variables[index].domain)
    assert hint[goal] == 883
    assert list(model.variables[goal].domain) == [883, 883]
    assert not study.to_solver_model(model).validate()
    model.objective.CopyFrom(source.objective)
    values = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    study.verify_assignment(model, [values[i] for i in range(len(model.variables))])
