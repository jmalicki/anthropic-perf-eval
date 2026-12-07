import json
from pathlib import Path

from ortools.sat import cp_model_pb2
import z3


def test_vector_balance_preserves_all_native_service_levels(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / "packages/cpsat_lab"))
    monkeypatch.syspath_prepend(str(root / "docs/research/native-proof-strength"))
    import vector_service

    proto = cp_model_pb2.CpModelProto()
    for upper in (400, 3816, 64, 1, 1, 1):
        proto.variables.add(domain=[0, upper])
    vector_service.vector_cut(proto, 0, 1, 2, [3, 4], 987, 5)
    row = proto.constraints[0]
    assert list(row.enforcement_literal) == [5]
    vals = [z3.Int(f"v{i}") for i in range(6)]
    prefix, shifts, credit, k0, k1, short = vals
    mid_core, late_core = z3.Ints("mid_core late_core")
    proof = z3.Solver()
    for v, d in zip(vals, proto.variables, strict=True):
        proof.add(v >= d.domain[0], v <= d.domain[-1])
    proof.add(
        z3.Implies(
            short == 1,
            z3.And(prefix + mid_core + late_core == 6177 - shifts, mid_core + k0 + k1 <= 5190, 8 * late_core <= credit),
        )
    )
    lhs = sum(w * vals[i] for i, w in zip(row.linear.vars, row.linear.coeffs, strict=True))
    proof.add(z3.Not(z3.Implies(short == 1, lhs >= row.linear.domain[0])))
    assert proof.check() == z3.unsat


def test_separate_vector_count_detects_weighted_prefix_false_positive():
    # K=0, store credit=64. A partial compiler calendar attains these startup totals.
    folder = Path(__file__).resolve().parents[1] / "docs/research/native-proof-strength"
    receipt = json.loads((folder / "startup-service-replay.json").read_text())
    alu = sum(row["cumul_alu"] for row in receipt["engines"])
    valu = sum(row["cumul_valu"] for row in receipt["engines"])
    assert (alu, valu) == (125, 72)
    assert alu + 8 * valu == receipt["core"] == 701 >= 691
    assert 5273 - 72 - 8 == 5193 > 5190
    assert 907 + 72 == 979
