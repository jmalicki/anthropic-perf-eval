"""Check the K5 issue conservation row construction."""

import gzip
import hashlib
import importlib.util
import json
from pathlib import Path

import z3

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "docs/research/native-k5-startup"


def test_issue_and_interval_rows_follow_from_boolean_projection():
    for sign in (False, True):
        for first in (0, None):
            for last in (1, None):
                guard = z3.Bool("guard")
                presence = z3.Not(guard) if sign else guard
                t0, t1, t2 = z3.Bools("t0 t1 t2")
                thresholds = [z3.BoolVal(False) if first == 0 else t0, t1, z3.BoolVal(True) if last == 1 else t2]
                y0, y1 = z3.Bools("y0 y1")
                cast = lambda b: z3.If(b, 1, 0)
                solver = z3.Solver()
                solver.add(z3.Implies(thresholds[0], thresholds[1]), z3.Implies(thresholds[1], thresholds[2]))
                solver.add(y0 == z3.And(thresholds[1], z3.Not(thresholds[0]), presence))
                solver.add(y1 == z3.And(thresholds[2], z3.Not(thresholds[1]), presence))
                claims = z3.And(
                    cast(y0) <= cast(thresholds[1]) - cast(thresholds[0]),
                    cast(y1) <= cast(thresholds[2]) - cast(thresholds[1]),
                    cast(y0) + cast(y1) <= cast(thresholds[2]) - cast(thresholds[0]),
                    cast(y0) + cast(y1) <= cast(presence),
                )
                solver.add(z3.Not(claims))
                assert solver.check() == z3.unsat


def test_archived_w6_witness_satisfies_conservation():
    spec = importlib.util.spec_from_file_location("k5_conservation", FOLDER / "conservation.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    receipt = json.loads(gzip.decompress((FOLDER / "w6-witness.json.gz").read_bytes()))
    model, source, symbols, *_ = module.study.build(6, False)
    report = module.add_conservation(model, source, symbols, 6)
    assert report["issue_rows"] > 0 and report["tasks"] > 0
    module.study.check_assignment(model, list(bytes.fromhex(receipt["assignment_hex"])))


def test_hint_digest_uses_validated_snapshot(tmp_path, monkeypatch):
    from ortools.sat.python import cp_model

    spec = importlib.util.spec_from_file_location("k5_conservation_snapshot", FOLDER / "conservation.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    hint = tmp_path / "hint.gz"
    hint.write_bytes(b"original")
    symbols = {family: {} for family in ("thresholds", "guards", "issues")}

    def validate(data, width):
        assert data == b"original" and width == 6
        hint.write_bytes(b"replacement")
        return symbols, []

    monkeypatch.setattr(module.study, "read_hint_bytes", validate)
    monkeypatch.setattr(module.study, "build", lambda *args: (cp_model.CpModel(), None, symbols))
    monkeypatch.setattr(module.study, "check_assignment", lambda *args: None)
    monkeypatch.setattr(module, "add_conservation", lambda *args: {})
    result = module.compare(6, hint, 1)
    assert result["hint_sha256"] == hashlib.sha256(b"original").hexdigest()
