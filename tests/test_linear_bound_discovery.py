from itertools import product
from pathlib import Path
import runpy

from ortools.sat import cp_model_pb2


study = runpy.run_path(str(Path(__file__).resolve().parents[1] / "docs/research/linear-bound-discovery/discover.py"))
discover = study["discover"]
MAX = (1 << 63) - 1
MIN = -(1 << 63)


def add(model, terms, domain, guards=()):
    row = model.constraints.add(enforcement_literal=guards).linear
    row.vars.extend(v for v, _ in terms)
    row.coeffs.extend(a for _, a in terms)
    row.domain.extend(domain)


def test_rational_combination_and_integer_rounding():
    model = cp_model_pb2.CpModelProto()
    for name in ("t", "x"):
        model.variables.add(name=name, domain=[-10, 10])
    add(model, [(0, 1), (1, -2)], [2, 2, 8, MAX])
    add(model, [(0, -1), (1, -3)], [MIN, -1])
    raw = model.SerializeToString()
    result = discover(model, [0, 1], 0)
    assert result["bound"] == 2
    assert [s["weight"] for s in result["sides"]] == [3, 2]
    assert result["rhs"] == 8 and result["target_coefficient"] == 5
    assert result["residual_variables"] == 0
    assert discover(model, [0, 1], 0, max_pairs=0)["bound"] < 2
    assert model.SerializeToString() == raw
    for t, x in product(range(-10, 11), repeat=2):
        if (t - 2 * x == 2 or t - 2 * x >= 8) and -t - 3 * x <= -1:
            assert t >= result["bound"]


def test_conditional_bound_projects_box_but_does_not_cut_other_branch():
    model = cp_model_pb2.CpModelProto()
    for domain in ((-8, 8), (-4, -2, 0, 1), (0, 1)):
        model.variables.add(domain=domain)
    add(model, [(0, 2), (1, 1)], [-4, MAX], [~2])
    conditional = discover(model, [0], 0, guards=[~2])
    assert conditional["bound"] == -2 and conditional["guards"] == [~2]
    assert discover(model, [0], 0)["bound"] == -8
    for t, x, flag in product(range(-8, 9), (-4, -3, -2, 0, 1), (0, 1)):
        if flag == 0 and 2 * t + x >= -4:
            assert t >= conditional["bound"]


def test_real_compiler_premises(monkeypatch):
    import gzip

    root = Path(__file__).resolve().parents[1]
    folder = root / "docs/research/cpsat-lab-three-round-core"
    monkeypatch.syspath_prepend(str(folder))
    from relative_flow import augment
    from certificate import STUDY

    model = augment(gzip.decompress((STUDY / "native-model.pb.gz").read_bytes()))
    t = study["named"](model, "makespan")
    indices = [
        i
        for i, c in enumerate(model.constraints)
        if c.name.startswith("select_pair_tail_") or c.name == "select_flow_before_drain"
    ]
    report = discover(model, indices, t)
    assert (report["target_coefficient"], report["rhs"], report["bound"]) == (5, 266, 54)
    assert report["guards"] == [] and report["residual_variables"] == 0
