"""Reject mixed native replay artifacts before pinning a constant choice."""

import builtins
import json
from hashlib import sha256
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace

import pytest


STUDY = Path(__file__).resolve().parents[1] / "docs/research/resident-scalar-const/fixed_calendar.py"


@pytest.fixture
def baseline(tmp_path, monkeypatch):
    original_import = builtins.__import__

    def import_without_solver(name, *args, **kwargs):
        if name.split(".", 1)[0] in {"cpsat_lab", "ortools"}:
            raise AssertionError(f"fixed-calendar verification tried to import {name}")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_without_solver)
    original = tmp_path / "original"
    original.mkdir()
    artifacts = {
        "model.pb": b"native CP-SAT model",
        "solution.json": b"[1, 1]",
        "schedule.json": json.dumps(
            {"ssa_ops": [{"cycle": 1, "srcs": [{"Imm": value}]} for value in (3, 27)]}
        ).encode(),
    }
    (tmp_path / "model.pb").write_bytes(artifacts["model.pb"])
    for name, data in artifacts.items():
        (original / name).write_bytes(data)
    (original / "replay.json").write_text(
        json.dumps(
            dict(proved=True, replay_artifacts={name: sha256(data).hexdigest() for name, data in artifacts.items()})
        )
    )
    return original, run_path(str(STUDY))


def test_accepts_verified_baseline_and_checks_issue_clocks(baseline):
    original, study = baseline
    _, assignment, ssa_ops, _ = study["verified_baseline"](original.parent)
    model = SimpleNamespace(variables=[SimpleNamespace(name=name) for name in ("c0", "c1")])
    assert list(study["baseline_issue_variables"](model, assignment, ssa_ops)) == [0, 1]
    with pytest.raises(ValueError, match="issue clocks differ"):
        study["baseline_issue_variables"](model, [1, 0], ssa_ops)


def test_rejects_swapped_schedule_with_same_clocks_and_length(baseline):
    original, study = baseline
    schedule = original / "schedule.json"
    contents = json.loads(schedule.read_bytes())
    contents["ssa_ops"].reverse()
    schedule.write_text(json.dumps(contents))
    with pytest.raises(ValueError, match="do not match the verified native replay"):
        study["verified_baseline"](original.parent)


def test_rejects_different_source_or_assignment(baseline):
    original, study = baseline
    source = original.parent / "model.pb"
    expected = source.read_bytes()
    source.write_bytes(b"different CP-SAT source")
    with pytest.raises(ValueError, match="different exported model"):
        study["verified_baseline"](original.parent)
    source.write_bytes(expected)
    (original / "solution.json").write_text("[1, 2]")
    with pytest.raises(ValueError, match="do not match the verified native replay"):
        study["verified_baseline"](original.parent)
