from itertools import product

from ortools.sat import cp_model_pb2
import pytest

from scripts.research.temporal_domain_closure import close_temporal_domains


def _model():
    m = cp_model_pb2.CpModelProto()
    for name, domain in (("x", [-3, 1, 3, 6]), ("y", [-4, 8]), ("z", [-1, 8]), ("gate", [0, 1]), ("one", [1, 1])):
        m.variables.add(name=name, domain=domain)

    def row(name, terms, bounds, guards=()):
        c = m.constraints.add(name=name)
        c.enforcement_literal.extend(guards)
        c.linear.vars.extend(i for i, _ in terms)
        c.linear.coeffs.extend(k for _, k in terms)
        c.linear.domain.extend(bounds)

    row("unary scaled", [(0, -2), (4, 1)], [-10, 2], [4])
    row("scaled lag", [(0, -2), (1, 2), (4, 1)], [2, 6])
    row("positive lag", [(1, -1), (2, 1)], [1, 4])
    row("cycle", [(0, 1), (2, -1)], [-5, 1])
    row("free guard", [(0, 1)], [3, 6], [3])
    row("false guard", [(1, 1)], [-4, -2], [-5])
    m.solution_hint.vars.extend([0, 1, 2, 3])
    m.solution_hint.values.extend([3, 4, 5, 1])
    return m


def _allows(model, assignment):
    def inside(x, domain):
        return any(a <= x <= b for a, b in zip(domain[::2], domain[1::2], strict=True))

    if not all(inside(x, v.domain) for x, v in zip(assignment, model.variables, strict=True)):
        return False
    for row in model.constraints:
        if any(assignment[i if i >= 0 else -1 - i] != int(i >= 0) for i in row.enforcement_literal):
            continue
        if not inside(
            sum(assignment[i] * c for i, c in zip(row.linear.vars, row.linear.coeffs, strict=True)), row.linear.domain
        ):
            return False
    return True


def test_projection_keeps_every_assignment_and_free_enforcement():
    original = _model()
    closed = cp_model_pb2.CpModelProto.FromString(original.SerializeToString())
    stats = close_temporal_domains(closed)
    assert stats["edges"] == 6 and stats["variables_tightened"] >= 2
    assert list(closed.variables[0].domain) == [0, 1, 3, 5]
    assert list(closed.constraints) == list(original.constraints)
    for values in product(range(-3, 7), range(-4, 9), range(-1, 9), range(2), [1]):
        assert _allows(original, values) == _allows(closed, values)


def test_bad_potential_rejected():
    model = _model()
    model.solution_hint.values[1] = 0
    with pytest.raises(ValueError, match="active temporal difference"):
        close_temporal_domains(model)


def test_target_projection_preserves_all_solutions_within_the_horizon():
    original = _model()
    original.variables[2].name = "makespan"
    closed = cp_model_pb2.CpModelProto.FromString(original.SerializeToString())
    stats = close_temporal_domains(closed, makespan_limit=4)
    assert stats["hints_dropped"] > 0
    assert 2 not in closed.solution_hint.vars
    for values in product(range(-3, 7), range(-4, 9), range(-1, 9), range(2), [1]):
        assert _allows(closed, values) == (values[2] <= 4 and _allows(original, values))
    before = original.SerializeToString()
    with pytest.raises(ValueError, match="empty domain"):
        close_temporal_domains(original, makespan_limit=-10)
    assert original.SerializeToString() == before
