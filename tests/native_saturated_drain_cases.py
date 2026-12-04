from itertools import product
from pathlib import Path

import z3
from ortools.sat import cp_model_pb2


def test_owner_loss_rows_have_exact_minimum(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    for directory in ("packages/cpsat_lab", "docs/research/native-proof-strength"):
        monkeypatch.syspath_prepend(str(root / directory))
    from saturated_drain import add_pooled_rows

    model = cp_model_pb2.CpModelProto()
    for bounds in ((7, 12), (0, 11), (0, 10), (0, 1), (0, 1), (0, 1)):
        model.variables.add(domain=bounds)
    add_pooled_rows(model, 0, 2, [(1, 3, 1), (1, 4, 1), (1, 5, 2)], [9, 7, 2, 0, 0, 1])
    for store, bits, q in product(range(9), product((0, 1), repeat=3), range(5)):
        expected = sum(bits) if store == 8 else bits[2] if store == 7 else 0
        extensions = []
        for loss in range(4):
            values = [9, store, q, *bits, loss]
            ok = True
            for row in model.constraints:
                lhs = sum(a * values[i] for a, i in zip(row.linear.coeffs, row.linear.vars, strict=True))
                ok &= row.linear.domain[0] <= lhs <= row.linear.domain[-1]
            if ok:
                extensions.append(loss)
        assert extensions == list(range(expected, min(q, 3) + 1))


def test_time_shift_couples_both_endpoints():
    # Allow four terminal stores with arbitrary three shift choices each.
    # A final store can supply at most three active vector opportunities and
    # a penultimate store can supply only its shortest-lag opportunity.
    solver = z3.Solver()
    early, inside, tail, span, shifts, extras = z3.Ints("early inside tail span shifts extras")
    solver.add(span >= 7, early <= 14, inside <= 6 * (span - 7), 6177 - shifts + extras == early + inside + tail)
    losses = []
    opportunities = []
    for j in range(4):
        d = z3.Int(f"d{j}")
        bits = [z3.Int(f"b{j}_{k}") for k in range(3)]
        solver.add(d >= 0)
        for b in bits:
            solver.add(b >= 0, b <= 1)
        losses.append(z3.If(d == 0, sum(bits), z3.If(d == 1, bits[2], 0)))
        opportunities.append(z3.If(d == 0, 3, z3.If(d == 1, 1, 0)))
    solver.add(sum(opportunities) <= 8, tail <= sum(opportunities) - sum(losses))
    slack = 6 * span + shifts - extras - 6197
    solver.add(slack < 14 - early + sum(losses))
    assert solver.check() == z3.unsat
