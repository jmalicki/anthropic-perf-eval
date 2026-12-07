"""Proof and source checks for the guarded native scalar startup bound."""

import gzip
from pathlib import Path

from ortools.sat import cp_model_pb2
import z3


def test_scalar_capacity_row_and_guard(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / "docs/research/native-proof-strength"))
    import scalar_service

    proto = cp_model_pb2.CpModelProto()
    for lo, hi in ((0, 3816), (0, 84), (0, 840), (0, 1)):
        proto.variables.add(domain=[lo, hi])
    scalar_service.scalar_cut(proto, 0, 1, 2, 3)
    assert len(proto.variables) == 4 and len(proto.constraints) == 1
    row = proto.constraints[0]
    assert list(row.enforcement_literal) == [3]
    s, v, p, guard = z3.Ints("s v p guard")
    start_alu, middle_alu, drain_alu = z3.Ints("start_alu middle_alu drain_alu")
    proof = z3.Solver()
    proof.add(
        guard == 1,
        s >= 0,
        v >= 0,
        p >= 0,
        start_alu >= 0,
        p == start_alu + 8 * v,
        middle_alu >= 0,
        middle_alu <= 865 * 12,
        drain_alu >= 0,
        drain_alu <= 24,
        start_alu + middle_alu + drain_alu >= 3239 + 8 * s,
    )
    terms = sum(k * [s, v, p, guard][i] for i, k in zip(row.linear.vars, row.linear.coeffs, strict=True))
    proof.add(terms > row.linear.domain[-1])
    assert proof.check() == z3.unsat
    # The row is disabled when the original makespan guard is false.
    assert list(row.linear.domain) == [-(1 << 63), 7165]
    assert 8 * (904 + 69) <= 638 + 7165
    assert 8 * (912 + 72) > 701 + 7165
    outside = z3.Solver()
    outside.add(guard == 0, s == 912, v == 72, p == 701, z3.Implies(guard == 1, terms <= row.linear.domain[-1]))
    assert outside.check() == z3.sat


def test_original_model_scalar_workload_and_domain_audit(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / "docs/research/native-proof-strength"))
    import scalar_service
    from scripts.research.cpsat_incumbent_neighborhood import enabled, hint_values

    raw = gzip.decompress((root / "docs/research/native-proof-strength/native-control.pb.gz").read_bytes())
    source = cp_model_pb2.CpModelProto.FromString(raw)
    core, alu, fixed, groups, shifts = scalar_service.audit_source(source)
    hint = hint_values(source)
    assert fixed == 3239 and len(groups) == 3816 and hint[shifts] == 904
    assert sum(i.guard is None or enabled([i.guard], hint) for i in alu) == 3239 + 8 * 904 == 10471
    assert len(core) > len(alu)
    capacity = next(c for c in source.constraints if c.name == "cumul_alu").cumulative.capacity
    capacity.offset = 13
    try:
        scalar_service.audit_source(source)
    except ValueError:
        pass
    else:
        raise AssertionError("modified ALU capacity was not rejected")
