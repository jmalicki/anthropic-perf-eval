from itertools import product
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
import z3


def test_translation_preserves_guarded_source_differences(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    for folder in ("packages/cpsat_lab", "docs/research/native-proof-strength"):
        monkeypatch.syspath_prepend(str(root / folder))
    from global_service import relative_bounds

    model = cp_model_pb2.CpModelProto()
    for name, domain in (("m", [4, 8]), ("x", [0, 7]), ("y", [0, 7]), ("g", [0, 1])):
        model.variables.add(name=name, domain=domain)
    for terms, lag, guards in (([(0, 1), (1, -1)], 1, ()), ([(1, 1), (2, -1)], 2, [~3])):
        eq = model.constraints.add(enforcement_literal=guards).linear
        eq.vars.extend(i for i, _ in terms)
        eq.coeffs.extend(c for _, c in terms)
        eq.domain.extend([lag, (1 << 63) - 1])
    high, bounds, _, _, conditional = relative_bounds(model, 0)
    n = len(model.variables)
    assert high == 8 and -bounds[n + 1] == high - 1
    assert -conditional[~3][n + 2] == high - 3
    for m, x, y, g in product(range(4, 9), range(8), range(8), range(2)):
        if x + 1 > m or (not g and y + 2 > x):
            continue
        for i, v in enumerate((m, x, y, g)):
            shifted = v + high - m
            assert bounds[i] <= shifted <= -bounds[n + i]
            arm = conditional.get(3 if g else ~3, {})
            assert arm.get(i, bounds[i]) <= shifted <= -arm.get(n + i, bounds[n + i])


def test_integer_service_rows_follow_at_any_makespan():
    m, k, shifts, p3, d, v4, vlate = z3.Ints("m k shifts p3 d v4 vlate")
    solver = z3.Solver()
    solver.add(m >= 7, k >= 0, p3 <= 74, d <= 64, v4 <= 14, 8 * vlate <= d)
    solver.add(52655 + 8 * k <= p3 + 60 * (m - 6) + d)
    solver.add(6177 - shifts + k <= v4 + 6 * (m - 7) + vlate)
    solver.add(z3.Or(60 * m - 8 * k < 52877, 6 * m + shifts - k < 6197))
    assert solver.check() == z3.unsat


def test_translated_nonnegative_time_cannot_mask_negative_source_work(monkeypatch):
    import pytest

    root = Path(__file__).resolve().parents[1]
    for folder in ("packages/cpsat_lab", "docs/research/native-proof-strength"):
        monkeypatch.syspath_prepend(str(root / folder))
    from global_service import geometry
    from endpoint import read_model
    from joint_flow import hint_values
    from scripts.research.cpsat_schedule_crossover import verify_assignment

    folder = root / "docs/research/native-proof-strength"
    proto = cp_model_pb2.CpModelProto.FromString(read_model(folder / "native-control.pb.gz"))
    alu = next(r.cumulative for r in proto.constraints if r.name == "cumul_alu")
    makespan = proto.objective.vars[0]
    for t in range(-10, 0):
        var = len(proto.variables)
        proto.variables.add(name=f"prestart_{-t}", domain=[t, t])
        lag = proto.constraints.add().linear
        lag.vars.extend([var, makespan])
        lag.coeffs.extend([1, -1])
        lag.domain.extend([-12027, (1 << 63) - 1])
        for _ in range(12):
            index = len(proto.constraints)
            interval = proto.constraints.add().interval
            for expr, offset in ((interval.start, 0), (interval.end, 1)):
                expr.vars.append(var)
                expr.coeffs.append(1)
                expr.offset = offset
            interval.size.offset = 1
            alu.intervals.append(index)
            alu.demands.add(offset=1)
    verify_assignment(proto, hint_values(proto))
    with pytest.raises(ValueError, match="before tick zero"):
        geometry(proto.SerializeToString(deterministic=True))


def test_transferred_solution_keeps_original_coordinates_for_compiler_replay(monkeypatch, tmp_path):
    root = Path(__file__).resolve().parents[1]
    for folder in ("packages/cpsat_lab", "docs/research/native-proof-strength"):
        monkeypatch.syspath_prepend(str(root / folder))
    from endpoint import read_model
    from scripts.research.cpsat_schedule_crossover import verify_assignment
    from transfer_service import build, solve_for_replay

    raw = read_model(root / "docs/research/cpsat-lab-three-round/native-model.pb.gz")
    candidate, _ = build(raw, budget=1)
    directory = tmp_path / "replay"
    report = solve_for_replay(raw, candidate, directory, budget=1, backstop=60)
    assert report["status"] in ("FEASIBLE", "OPTIMAL")
    assert (directory / "model.pb").read_bytes() == raw
    values = json.loads((directory / "solution.json").read_text())
    verify_assignment(candidate, values)
