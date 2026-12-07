from itertools import product

from ortools.sat import cp_model_pb2
import pytest

from scripts.research.native_shift_capacity import MAX_INT, ShiftCapacity


def model_fixture():
    model = cp_model_pb2.CpModelProto()
    for name, lo, hi in [
        ("makespan", 1, 3),
        ("shift_10", 0, 1),
        ("shift_20", 0, 1),
        ("select", 0, 1),
        ("fixed_valu", 7, 7),
        ("fixed_alu", 3, 3),
    ]:
        model.variables.add(name=name, domain=[lo, hi])
    for name, variables, coefficients in [
        ("capacity_valu", [0, 1, 2, 3, 4], [6, 1, 1, -1, -1]),
        ("capacity_alu", [0, 1, 2, 5], [12, -8, -8, -1]),
    ]:
        row = model.constraints.add(name=name).linear
        row.vars.extend(variables)
        row.coeffs.extend(coefficients)
        row.domain.extend([0, MAX_INT])
    return model


def holds(model, assignment):
    for row in model.constraints:
        linear = row.linear
        value = sum(assignment[v] * c for v, c in zip(linear.vars, linear.coeffs, strict=True))
        if not linear.domain[0] <= value <= linear.domain[-1]:
            return False
    return True


def test_shift_bounds_and_exact_projection():
    original = model_fixture()
    capacity = ShiftCapacity.from_model(original)
    assert capacity.bounds(original, 1) == (1, 1)
    assert capacity.bounds(original, 2) == (0, 2)
    factored = cp_model_pb2.CpModelProto()
    factored.CopyFrom(original)
    capacity.factor(factored)
    assert not factored.solution_hint.vars
    for h, a, b, select in product(range(1, 4), (0, 1), (0, 1), (0, 1)):
        assignment = [h, a, b, select, 7, 3]
        extensions = [s for s in range(3) if holds(factored, [*assignment, s])]
        assert extensions == ([a + b] if holds(original, assignment) else [])
        if extensions:
            lo, hi = capacity.bounds(original, h)
            assert lo <= a + b <= hi


def test_fixed_shift_and_partial_hint():
    model = model_fixture()
    model.variables[2].domain[:] = [1, 1]
    model.solution_hint.vars.append(1)
    model.solution_hint.values.append(0)
    capacity = ShiftCapacity.from_model(model)
    assert capacity.bounds(model, 3) == (1, 2)
    capacity.factor(model)
    assert list(model.solution_hint.values) == [0, 1]


def test_conditional_or_malformed_capacity_is_refused():
    model = model_fixture()
    model.constraints[0].enforcement_literal.append(3)
    with pytest.raises(ValueError, match="unconditional"):
        ShiftCapacity.from_model(model)
    del model.constraints[0].enforcement_literal[:]
    model.constraints[0].linear.coeffs[1] = 2
    with pytest.raises(ValueError, match="coefficients"):
        ShiftCapacity.from_model(model)


def test_consumer_minimum_preserves_all_conditional_lane_assignments():
    from scripts.research.consumer_lane_minimum import share_consumer_minima

    model = cp_model_pb2.CpModelProto()
    for name in ["source", "guard", *[f"alu_c7_{i}" for i in range(8)]]:
        model.variables.add(name=name, domain=[0, 1])
    for lane in range(8):
        row = model.constraints.add(name=f"shift_alu_prec_7_{lane}_dep_0_off", enforcement_literal=[1])
        row.linear.vars.extend([2 + lane, 0])
        row.linear.coeffs.extend([1, -1])
        row.linear.domain.extend([1, MAX_INT])
    extra = model.constraints.add(name="shift_alu_prec_incomplete_valu").linear
    extra.vars.extend([2, 0])
    extra.coeffs.extend([1, -1])
    extra.domain.extend([1, MAX_INT])
    model.solution_hint.vars.extend(range(2, 10))
    model.solution_hint.values.extend([0] + [1] * 7)
    assert share_consumer_minima(model) == dict(minima=1, producer_bounds=1, rows_saved=6)
    assert model.solution_hint.values[-1] == 0
    kept, incomplete, definition = model.constraints
    assert list(kept.enforcement_literal) == [1]
    assert list(kept.linear.vars) == [10, 0]
    assert list(incomplete.linear.vars) == [2, 0]
    terms = definition.lin_max.exprs
    assert sorted((list(t.vars), list(t.coeffs)) for t in terms) == [([i], [-1]) for i in range(2, 10)]
    assert list(definition.lin_max.target.vars) == [10]
    assert list(definition.lin_max.target.coeffs) == [-1]
    for source, guard, *lanes in product((0, 1), repeat=10):
        old = not guard or all(t >= source + 1 for t in lanes)
        assignments = [m for m in (0, 1) if -m == max(-t for t in lanes) and (not guard or m >= source + 1)]
        assert assignments == ([min(lanes)] if old else [])


def test_joint_arithmetic_eliminates_shifts_and_rounds_integer_bound():
    model = model_fixture()
    capacity = ShiftCapacity.from_model(model)
    assert capacity.joint_arithmetic(model) == 2
    cut = model.constraints[-1].linear
    # 60H - 8*select >= 59 reduces to 15H - 2*select >= 15.
    assert dict(zip(cut.vars, cut.coeffs, strict=True)) == {0: 15, 3: -2}
    assert list(cut.domain) == [15, MAX_INT]
    original = model_fixture()
    for h, a, b, select in product(range(1, 4), (0, 1), (0, 1), (0, 1)):
        assignment = [h, a, b, select, 7, 3]
        assert holds(original, assignment) == holds(model, assignment)
