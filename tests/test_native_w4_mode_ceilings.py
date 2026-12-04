"""Check source ternary sites and the single-arm projection construction."""

import gzip
import runpy
from pathlib import Path

import pytest
from ortools.sat import cp_model_pb2

ROOT = Path(__file__).resolve().parents[1]
STUDY = runpy.run_path(str(ROOT / "docs/research/native-w4-mode-ceilings/study.py"))


def test_source_discovers_only_exact_three_arm_sites():
    raw = gzip.decompress((ROOT / "docs/research/native-proof-strength/native-control.pb.gz").read_bytes())
    result = STUDY["sites"](raw)
    assert [x["site"] for x in result] == ["28", "50", "2167"]
    p = cp_model_pb2.CpModelProto.FromString(raw)
    next(row for row in p.constraints if row.name == result[0]["source_row"]).linear.domain[:] = [0, 1]
    with pytest.raises(ValueError, match="exactly three"):
        STUDY["sites"](p.SerializeToString())


def test_arm_projection_fixes_only_selected_source_mode():
    raw = gzip.decompress((ROOT / "docs/research/native-proof-strength/native-control.pb.gz").read_bytes())
    site = STUDY["sites"](raw)[0]
    model, _, symbols, _, _, _ = STUDY["build_arm"](raw, site, 2)
    assert not model.validate()
    constraints = model.proto.constraints
    last = constraints[len(constraints) - 1]
    row = last.linear
    assert list(row.vars) == [symbols["guards"][site["indices"][2]].index]
    assert list(row.coeffs) == [1] and list(row.domain) == [1, 1]
    for index in site["indices"].values():
        assert list(model.proto.variables[symbols["guards"][index].index].domain) == [0, 1]
