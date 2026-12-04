from itertools import product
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
