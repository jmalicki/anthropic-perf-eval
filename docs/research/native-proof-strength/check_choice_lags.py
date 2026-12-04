"""Check ternary lag projection, source binding, and signed budget rounding on finite domains."""

from itertools import product

from ortools.sat import cp_model_pb2

from check_prefix_work import valid
from choice_lags import add_choice_lags, add_optional_budget, add_source_lags
from optimizer import MAX, MIN, linear, new_var


def check_lags():
    for k, guard, (low, high) in product((-3, 2), (None, 3, ~3), ((1, MAX), (MIN, 2), (-1, 3))):
        p = cp_model_pb2.CpModelProto()
        for name, upper in (("x", 4), ("y", 4), ("b", 1), ("g", 1)):
            new_var(p, name, 0, upper)
        linear(p, "input", [(0, 1), (1, -1), (2, k)], low, high, guard)
        strengthened = cp_model_pb2.CpModelProto.FromString(p.SerializeToString())
        add_choice_lags(strengthened, {2, 3})
        for values in product(range(5), range(5), range(2), range(2)):
            assert valid(p, values) == valid(strengthened, values)
        raw = p.SerializeToString()
        add_source_lags(p, raw)
        assert p == strengthened
        p.constraints[0].linear.coeffs[0] *= -1
        try:
            add_source_lags(p, raw)
        except ValueError:
            pass
        else:
            raise AssertionError("accepted a changed source clock coefficient")


def check_budget():
    charges = {0: 8, ~1: 16, 2: 8}
    for budget in (-7, 0, 7, 8, 16, 23, 25, 53):
        p = cp_model_pb2.CpModelProto()
        for name in ("a", "b", "c", "short"):
            new_var(p, name, 0, 1)
        add_optional_budget(p, charges, budget, 3)
        for a, b, c, short in product(range(2), repeat=4):
            expected = not short or 8 * a + 16 * (1 - b) + 8 * c <= budget
            assert valid(p, (a, b, c, short)) == expected


def check_groups():
    from choice_groups import add_group_budgets, choice_groups

    p = cp_model_pb2.CpModelProto()
    for i in range(5):
        new_var(p, str(i), 0, 1)
    for owner, members in ((3, (0, 1)), (4, (2,))):
        terms = [(i, 1) for i in members]
        linear(p, "need_consumer", terms, 1, MAX, owner)
        linear(p, "no_consumer", terms, 0, 0, ~owner)
    charged = dict.fromkeys(range(5), 8)
    assert choice_groups(p, charged) == {3: {0, 1}, 4: {2}}
    for values in product(range(2), repeat=5):
        if valid(p, values):
            groups = sum(values[3:])
            consumers = sum(values[:3])
            assert groups <= consumers
            assert sum(values) >= 2 * groups
            assert consumers == 0 or sum(values) >= consumers + 1
    groups = choice_groups(p, charged)
    raw = p.SerializeToString()
    for budget in range(7):
        augmented = cp_model_pb2.CpModelProto.FromString(raw)
        guard = new_var(augmented, "short", 0, 1)
        add_group_budgets(augmented, groups, budget, guard)
        for assignment in product(range(2), repeat=6):
            if valid(p, assignment) and (not assignment[5] or sum(assignment[:5]) <= budget):
                assert valid(augmented, assignment)
    # An inactive owner excluding fewer consumers fails to establish the OR.
    p.constraints[1].linear.vars.pop()
    p.constraints[1].linear.coeffs.pop()
    try:
        choice_groups(p, charged)
    except ValueError:
        pass
    else:
        raise AssertionError("accepted incomplete group coverage")


if __name__ == "__main__":
    check_lags()
    check_budget()
    check_groups()
