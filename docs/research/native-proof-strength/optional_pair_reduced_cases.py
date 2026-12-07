"""Exercise the signed-guard source implication without invoking a solver."""

import sys
from pathlib import Path

from ortools.sat import cp_model_pb2

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "packages/cpsat_lab"), str(ROOT / "docs/research/native-proof-strength")]
from optional_pair_reduced_calibration import relative_closure


def make_model(include_complement):
    m = cp_model_pb2.CpModelProto()
    m.variables.add(name="before", domain=[0, 100])
    m.variables.add(name="after", domain=[0, 100])
    m.variables.add(name="mode", domain=[0, 1])
    for guard, lag in [(2, 2), (~2, 4)] if include_complement else [(2, 2)]:
        row = m.constraints.add(enforcement_literal=[guard]).linear
        row.vars.extend([1, 0])
        row.coeffs.extend([1, -1])
        row.domain.extend([lag, (1 << 63) - 1])
    return m


def test_relative_closure_needs_both_modes_and_keeps_weaker_arm():
    assert relative_closure(make_model(True), 0)[1] == 2
    assert relative_closure(make_model(False), 0)[1] == -100


if __name__ == "__main__":
    test_relative_closure_needs_both_modes_and_keeps_weaker_arm()
