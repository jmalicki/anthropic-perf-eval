"""Check the source-backed FLOW pattern projection and exact auxiliary channels."""

import gzip
import importlib.util
import itertools
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / "docs/research/cpsat-lab-flow-pattern"


def load(name):
    spec = importlib.util.spec_from_file_location(name, DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_projection_exact_over_every_pattern():
    result = load("projection").enumerate_patterns()
    assert result["patterns"] == 256
    assert result["histograms"] == 35
    assert result["minimum_distribution"] == {54: 145, 55: 72, 56: 30, 57: 8, 58: 1}
    assert result["exact_minus_formula_difference"] == {0: 256}


def test_mode_channels_are_exact_for_every_boolean_pair():
    for x, y, z in itertools.product((0, 1), repeat=3):
        constraints = z + x <= 1 and z <= y and z + x - y >= 0
        assert constraints == (z == int(x == 0 and y == 1))


def test_original_optimal_assignment_extends_and_source_is_preserved():
    study = ROOT / "docs/research/cpsat-lab-three-round"
    raw = gzip.decompress((study / "native-model.pb.gz").read_bytes())
    base = cp_model_pb2.CpModelProto.FromString(raw)
    augmented = cp_model_pb2.CpModelProto.FromString(load("formulation").augment(raw, "seven"))
    values = json.loads(gzip.decompress((study / "native-54.solution.json.gz").read_bytes()))
    names = {v.name: i for i, v in enumerate(base.variables) if v.name.startswith("select_choice_")}
    for a, b in ((234, 236), (242, 244), (250, 252), (258, 260)):
        x, y = values[names[f"select_choice_{a}"]], values[names[f"select_choice_{b}"]]
        values.extend((int(x == 0 and y == 1), int(y == 0 and x == 1)))
    assert len(values) == len(augmented.variables)
    assert list(augmented.variables[: len(base.variables)]) == list(base.variables)
    assert list(augmented.constraints[: len(base.constraints)]) == list(base.constraints)
    assert augmented.objective == base.objective
    for constraint in augmented.constraints[len(base.constraints) :]:
        row = constraint.linear
        result = sum(values[v] * k for v, k in zip(row.vars, row.coeffs, strict=True))
        assert row.domain[0] <= result <= row.domain[-1]


def test_projected_rows_do_not_exclude_long_makespans():
    projection = load("projection")
    for modes in itertools.product(projection.PAIR_TYPES, repeat=4):
        assert projection.bounds(modes) <= 58 < 883
        assert projection.feasible(58, modes)  # The same clock witness extends to any larger makespan.
