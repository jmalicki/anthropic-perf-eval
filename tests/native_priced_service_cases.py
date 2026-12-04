"""Check the weighted drain bound by enumerating local terminal instruction states."""

from itertools import product
from pathlib import Path

import z3


def test_four_store_relaxation(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    for folder in ("packages/cpsat_lab", "docs/research/native-proof-strength"):
        monkeypatch.syspath_prepend(str(root / folder))
    from priced_service import drain_frontier

    bound = drain_frontier()
    witnessed = {}
    without_paths = 0
    # At each potential position choose scalar, vector in the drain, or vector outside.
    # The two triples are (two early siblings, one flexible); two penultimate
    # stores supply one further early-only role each. Absent stores can be padded
    # with outside positions.
    for modes in product(("scalar", "vector", "outside"), repeat=8):
        vectors = modes.count("vector")
        early = [modes[i] for i in (0, 1, 3, 4, 6, 7)]
        flexible = [modes[i] for i in (2, 5)]
        scalar = min(24, min(12, 8 * early.count("scalar")) + 8 * flexible.count("scalar"))
        without_paths = max(without_paths, scalar + 4 * vectors)
        forced_late = sum(modes[i + 2] == "scalar" and "vector" in modes[i : i + 2] for i in (0, 3))
        if 8 * forced_late > 12:
            continue
        witnessed[vectors] = max(witnessed.get(vectors, 0), scalar)
    assert without_paths == 44
    assert witnessed == bound
    assert max(4 * v + a for v, a in bound.items()) == 40


def test_rounded_price_inequality():
    m, s, k, a, v = z3.Ints("M S K head tail")
    solver = z3.Solver()
    solver.add(m >= 7, s >= 0, k >= 0, a <= 86, v <= 40)
    solver.add(3239 + 8 * s + 4 * (6177 - s + k) <= a + 36 * (m - 7) + v)
    solver.add(9 * m - s - k < 7019)
    assert solver.check() == z3.unsat


def test_startup_failure_leaves_receipt_path_available(monkeypatch, tmp_path):
    import sys
    import pytest

    root = Path(__file__).resolve().parents[1]
    for folder in ("packages/cpsat_lab", "docs/research/native-proof-strength"):
        monkeypatch.syspath_prepend(str(root / folder))
    from startup_scalar_vector_price import main

    output = tmp_path / "receipt.json"
    monkeypatch.setattr(sys, "argv", ["startup", str(tmp_path / "missing.pb.gz"), str(output)])
    with pytest.raises(FileNotFoundError):
        main()
    assert not output.exists()


def test_rounded_scalar_inequality():
    m, s, head, tail = z3.Ints("M S head tail")
    solver = z3.Solver()
    solver.add(m >= 7, s >= 0, head <= 42, tail <= 24)
    solver.add(3239 + 8 * s <= head + 12 * (m - 7) + tail)
    solver.add(3 * m - 2 * s < 815)
    assert solver.check() == z3.unsat
