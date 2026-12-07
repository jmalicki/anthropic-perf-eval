"""Source validation and mutation checks for native FLOW pair discovery."""

import gzip
import runpy
from pathlib import Path

import pytest
from ortools.sat import cp_model_pb2

ROOT = Path(__file__).resolve().parents[1]
MODULE = runpy.run_path(str(ROOT / "docs/research/discover-flow-pairs/discover.py"))


def load(name):
    raw = gzip.decompress((ROOT / f"docs/research/{name}/native-model.pb.gz").read_bytes())
    return cp_model_pb2.CpModelProto.FromString(raw)


def test_automatic_four_pair_certificate_matches_checked_reference():
    p = load("cpsat-lab-three-round")
    result = MODULE["discover"](p)
    ref = runpy.run_path(str(ROOT / "docs/research/cpsat-lab-three-round-core/certificate.py"))
    ref["check_model"](p)
    found = {tuple(member["clocks"]) for member in result["best"]["members"]}
    expected = {(f"c{a}", f"c{b}") for a, b, _ in ref["CHAINS"]}
    assert found == expected
    assert (result["ordinary_longest_path_bound"], result["best"]["bound"]) == (52, 54)
    assert (result["best"]["numerator"], result["best"]["denominator"]) == (266, 5)
    assert all(all(row is not None for row in pair["mode_channel_rows"]) for pair in result["best"]["members"])


def test_second_real_compiler_model_does_not_improve_longest_path():
    result = MODULE["discover"](load("cpsat-lab-reduced"))
    assert result["ordinary_longest_path_bound"] == 67
    assert result["best"]["bound"] == 56


def test_rejects_changed_flow_capacity():
    p = load("cpsat-lab-three-round")
    next(c for c in p.constraints if c.name == "cumul_flow").cumulative.capacity.offset = 2
    with pytest.raises(ValueError, match="capacity"):
        MODULE["discover"](p)


@pytest.mark.parametrize("kind", ["channel", "interval", "guard", "release"])
def test_invalidating_discovered_premise_loses_the_54_bound(kind):
    p = load("cpsat-lab-three-round")
    before = MODULE["discover"](p)["best"]
    pair = before["members"][0]
    if kind == "channel":
        p.constraints[pair["mode_channel_rows"][0]].enforcement_literal.append(0)
    elif kind == "interval":
        p.constraints[pair["interval_rows"][0]].interval.size.offset = 2
    elif kind == "guard":
        p.constraints[pair["mode_rows"][0]].enforcement_literal.append(0)
    else:
        name = pair["clocks"][0]
        next(v for v in p.variables if v.name == name).domain[0] -= 2
    after = MODULE["discover"](p)["best"]
    assert after is None or after["bound"] < 54
