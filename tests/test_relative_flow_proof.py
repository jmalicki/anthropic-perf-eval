"""Check projection of the native FLOW path proof, including longer schedules."""

import gzip
import importlib.util
import json
from pathlib import Path
from unittest.mock import patch
import sys

from ortools.sat import cp_model_pb2
import z3

STUDIES = Path(__file__).resolve().parents[1] / "docs/research"
CORE = STUDIES / "cpsat-lab-three-round-core"


def relative_module():
    spec = importlib.util.spec_from_file_location("relative_flow", CORE / "relative_flow.py")
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, "path", [str(CORE), *sys.path]):
        spec.loader.exec_module(module)
    return module


def test_all_added_constraints_follow_from_original_paths_and_flow_capacity():
    driver = relative_module()
    raw = gzip.decompress((driver.STUDY / "native-model.pb.gz").read_bytes())
    source = cp_model_pb2.CpModelProto.FromString(raw)
    augmented, summed = driver.augment(raw), driver.augment(raw, scalar=True)
    n = len(source.constraints)
    for variant, added in ((augmented, 5), (summed, 1)):
        assert len(variant.constraints) == n + added
        preserved = cp_model_pb2.CpModelProto()
        preserved.CopyFrom(variant)
        del preserved.constraints[n:]
        assert preserved == source

    variables = {var.name: i for i, var in enumerate(source.variables) if var.name}
    makespan = z3.Int("makespan")
    solver = z3.Solver()
    values = {variables["makespan"]: makespan}
    events = []
    for first, second, chain in driver.CHAINS:
        a, b = (z3.Int(f"c{x}") for x in (first, second))
        x, y = (z3.Int(f"mode{x}") for x in (first, second))
        solver.add(a >= 37, b >= 38, x >= 0, x <= 1, y >= 0, y <= 1)
        solver.add(b >= a + 1 + x, makespan >= b + len(chain) + 1 + y)
        values[variables[f"select_choice_{first}"]] = x
        values[variables[f"select_choice_{second}"]] = y
        events.extend(((a, x), (b, y)))
    for index, (clock, mode) in enumerate(events):
        for other_clock, other_mode in events[:index]:
            solver.add(z3.Implies(z3.And(mode == 0, other_mode == 0), clock != other_clock))
    # Read the emitted inequalities themselves. Makespan has no upper bound.
    for ct in list(augmented.constraints[n:]) + list(summed.constraints[n:]):
        linear = ct.linear
        assert not ct.enforcement_literal and len(linear.domain) == 2 and linear.domain[1] == driver.MAX
        expr = sum(k * values[v] for v, k in zip(linear.vars, linear.coeffs, strict=True))
        solver.push()
        solver.add(expr < linear.domain[0])
        assert solver.check() == z3.unsat
        solver.pop()
    solver.add(makespan == 54)
    assert solver.check() == z3.sat
    scheduled = json.loads(gzip.decompress((driver.STUDY / "native-54.solution.json.gz").read_bytes()))
    for ct in list(augmented.constraints[n:]) + list(summed.constraints[n:]):
        assert (
            sum(k * scheduled[v] for v, k in zip(ct.linear.vars, ct.linear.coeffs, strict=True)) >= ct.linear.domain[0]
        )
