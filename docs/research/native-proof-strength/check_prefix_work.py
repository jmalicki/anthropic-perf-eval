"""Exhaustively check the live prefix counter including inactive and negative guards."""

from itertools import product

from ortools.sat import cp_model_pb2 as pb

from endpoint import Issue
from optimizer import add_prefix_work, interior_optional_work, linear, new_var, prefix_core_expression, prefix_quotient


def valid(model, values):
    def literal(lit):
        return bool(values[lit]) if lit >= 0 else not values[~lit]

    for row in model.constraints:
        if not all(literal(lit) for lit in row.enforcement_literal):
            continue
        if row.HasField("bool_or"):
            if not any(literal(lit) for lit in row.bool_or.literals):
                return False
        elif row.HasField("linear"):
            value = sum(values[i] * k for i, k in zip(row.linear.vars, row.linear.coeffs, strict=True))
            if not any(
                lo <= value <= hi for lo, hi in zip(row.linear.domain[::2], row.linear.domain[1::2], strict=True)
            ):
                return False
        else:
            raise ValueError("unsupported test constraint")
    return True


def check_counter():
    # Prefix boundary, both polarities, a guard whose other arm is heavier,
    # and an interval whose release excludes it from any possible prefix.
    issues = [
        Issue(0, "cumul_alu", 0, None, 0, 9),
        Issue(1, "cumul_valu", 0, 4, 0, 9),
        Issue(2, "cumul_valu", 1, ~4, 0, 9),
        Issue(3, "cumul_valu", 1, 5, 0, 9),
        Issue(4, "cumul_alu", 2, ~5, 0, 9),
        Issue(5, "cumul_valu", 3, None, 3, 9),
    ]
    for first, second, choice, optional, short in product(range(5), range(5), range(2), range(2), range(2)):
        model = pb.CpModelProto()
        for i, value in enumerate((first, second, 0, 3, choice, optional, short)):
            new_var(model, f"input_{i}", 0, 9 if i < 4 else 1, value)
        work, _ = add_prefix_work(model, issues, 3)
        values = list(model.solution_hint.values)
        expected = int(first < 3) + 8 * (int(choice and first < 3) + int(not choice and second < 3))
        assert values[work] == expected
        assert valid(model, values)
        for i in range(7, work):
            corrupt = values.copy()
            corrupt[i] ^= 1
            assert not valid(model, corrupt)
        # Even when this proves too much work for a short schedule, a long
        # schedule retains the exact counter and remains admissible.
        linear(model, "conditional_test_limit", [(work, 1)], 0, 5, 6)
        assert valid(model, values) == (not short or expected <= 5)


def check_factoring():
    for work, credit, residual in product(range(19), range(-4, 5), (-9, 0, 3, 7, 95, 155)):
        model = pb.CpModelProto()
        idx = new_var(model, "work", 0, 24, work)
        q, rhs = prefix_quotient(model, idx, 8, residual, {idx: work})
        values = list(model.solution_hint.values)
        assert valid(model, values)
        assert (values[q] + credit >= rhs) == (work + 8 * credit >= residual)


def check_optional_middle():
    issues = [
        Issue(0, "cumul_alu", 0, None, 3, 5),
        Issue(1, "cumul_valu", 1, 2, 3, 5),
        Issue(2, "cumul_valu", 1, ~2, 3, 5),
        Issue(3, "cumul_valu", 1, 3, 2, 5),
        Issue(4, "cumul_alu", 1, ~3, 3, 5),
        Issue(5, "cumul_valu", 1, 4, 3, 7),
        Issue(6, "cumul_valu", 1, 5, 3, 6),
    ]
    assert interior_optional_work(issues, 3, 7) == {~3: 1, 5: 8}


def check_source_binding():
    source = pb.CpModelProto(name="source").SerializeToString()
    target = pb.CpModelProto(name="target")
    try:
        prefix_core_expression(target, source, 3)
    except ValueError as error:
        assert "target differs" in str(error)
    else:
        raise AssertionError("mismatched model accepted")


if __name__ == "__main__":
    check_source_binding()
    check_optional_middle()
    check_counter()
    check_factoring()
