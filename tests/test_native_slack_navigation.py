"""Exact coordinate extensions and search-policy preservation."""

import hashlib
import json
import importlib.util
from pathlib import Path

from ortools.sat import cp_model_pb2
import pytest
import z3

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "docs/research/native-slack-navigation/study.py"
spec = importlib.util.spec_from_file_location("slack_study", SCRIPT)
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)


def fixture(monkeypatch):
    p = cp_model_pb2.CpModelProto()
    p.variables.add(name="makespan", domain=[878, 12027])
    p.variables.add(name="total_shifted_ops", domain=[0, 3816])
    for i in range(323):
        p.variables.add(name=f"option_{i}", domain=[0, 1])
    row = p.constraints.add(name="relative_global_vector_service").linear
    row.vars.extend(range(325))
    row.coeffs.extend([6, 1, *([-1] * 323)])
    row.domain.extend([6197, (1 << 63) - 1])
    p.solution_hint.vars.extend(range(325))
    p.solution_hint.values.extend([883, 904, *([0] * 323)])
    old = p.search_strategy.add()
    old.variables.append(0)
    raw = p.SerializeToString(deterministic=True)
    monkeypatch.setattr(study, "SOURCE_SHA", hashlib.sha256(raw).hexdigest())
    return p, raw


def test_coordinate_extension_and_priority_preserve_source(monkeypatch):
    source, raw = fixture(monkeypatch)
    model, meta = study.coordinates(raw)
    assert (meta["k_hint"], meta["q_hint"], meta["q_max"], meta["optional_modes"]) == (0, 5, 69781, 323)
    assert len(model.variables) == len(source.variables) + 2
    assert len(model.constraints) == len(source.constraints) + 2
    assert model.objective == source.objective
    del model.variables[-2:]
    del model.constraints[-2:]
    del model.solution_hint.vars[-2:]
    del model.solution_hint.values[-2:]
    assert model == source
    priority, info = study.coordinates(raw, priority=True)
    assert info["original_strategies"] == len(source.search_strategy) == 1
    assert len(priority.search_strategy) == 3
    assert list(priority.search_strategy[0].exprs[0].vars) == [info["q"]]
    assert list(priority.search_strategy[1].exprs[0].vars) == [info["k"]]
    assert priority.search_strategy[2] == source.search_strategy[0]


def test_slack_domain_cannot_remove_a_source_assignment():
    m, s, k, q = z3.Ints("m s k q")
    check = z3.Solver()
    check.add(
        m >= 878,
        m <= 12027,
        s >= 0,
        s <= 3816,
        k >= 0,
        k <= 323,
        6 * m + s - k >= 6197,
        q == 6 * m + s - k - 6197,
        z3.Or(q < 0, q > 69781),
    )
    assert check.check() == z3.unsat


def test_every_arm_rejects_wrong_source_before_solving(tmp_path):
    for arm in ("raw", "coords", "fixed"):
        with pytest.raises(ValueError, match="checked two-row"):
            study.run(b"wrong source", arm, 1, True, tmp_path / "candidate.json")
    assert not (tmp_path / "candidate.json").exists()


def test_candidate_creation_is_exclusive_and_rejects_dangling_symlink(tmp_path):
    path = tmp_path / "candidate.json"
    study.write_candidate(path, "source-digest", [1, 2])
    assert json.loads(path.read_text()) == {"source_sha256": "source-digest", "values": [1, 2]}
    before = path.read_bytes()
    with pytest.raises(FileExistsError):
        study.write_candidate(path, "other", [3])
    assert path.read_bytes() == before
    link = tmp_path / "dangling.json"
    link.symlink_to(tmp_path / "absent.json")
    with pytest.raises(FileExistsError):
        study.write_candidate(link, "other", [3])
    assert link.is_symlink() and not (tmp_path / "absent.json").exists()
