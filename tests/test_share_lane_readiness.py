"""Check the exact projection and reference remapping of shared lane readiness."""

from itertools import product

from ortools.sat import cp_model_pb2
import pytest

from scripts.research.share_lane_readiness import share_lane_ready_times


def _fixture():
    model = cp_model_pb2.CpModelProto()
    for name, domain in (
        ("shift_0", [0, 1]),
        ("alu_c0_0", [0, 2]),
        ("c0", [0, 2]),
        ("c1", [0, 3]),
        ("c2", [0, 3]),
        ("c3", [0, 3]),
    ):
        model.variables.add(name=name, domain=domain)
    for destination in (3, 4, 5):
        for polarity, literal, producer in (("on", 0, 1), ("off", -1, 2)):
            row = model.constraints.add(
                name=f"shift_alu_prec_{destination}_dep_0_{polarity}", enforcement_literal=[literal]
            )
            row.linear.vars.extend((destination, producer))
            row.linear.coeffs.extend((1, -1))
            row.linear.domain.extend((1, (1 << 63) - 1))
    interval = model.constraints.add(name="existing_interval")
    interval.interval.start.offset = 0
    interval.interval.size.offset = 1
    interval.interval.end.offset = 1
    resource = model.constraints.add(name="existing_resource")
    resource.cumulative.intervals.append(6)
    resource.cumulative.demands.add(offset=1)
    resource.cumulative.capacity.offset = 1
    model.objective.vars.append(5)
    model.objective.coeffs.append(1)
    model.solution_hint.vars.extend(range(6))
    model.solution_hint.values.extend((0, 0, 1, 2, 2, 2))
    return model


def _satisfies_linear_rows(model, assignment):
    for row in model.constraints:
        if not row.HasField("linear") or not all(
            assignment[literal] if literal >= 0 else not assignment[-1 - literal] for literal in row.enforcement_literal
        ):
            continue
        value = sum(assignment[i] * coeff for i, coeff in zip(row.linear.vars, row.linear.coeffs, strict=True))
        if not any(lo <= value <= hi for lo, hi in zip(row.linear.domain[::2], row.linear.domain[1::2], strict=True)):
            return False
    return True


def test_ready_time_has_exactly_one_extension_and_preserves_calendar_references():
    original = _fixture()
    model = cp_model_pb2.CpModelProto()
    model.CopyFrom(original)
    assert share_lane_ready_times(model) == {"ready_variables": 1, "reader_pairs": 3, "rows_saved": 1}
    assert model.variables[:-1] == original.variables
    assert model.objective == original.objective
    assert list(model.solution_hint.vars) == list(range(7))
    assert list(model.solution_hint.values) == [0, 0, 1, 2, 2, 2, 1]
    resource = next(row.cumulative for row in model.constraints if row.name == "existing_resource")
    (interval,) = resource.intervals
    assert list(resource.intervals) != list(original.constraints[7].cumulative.intervals)
    assert model.constraints[interval] == original.constraints[6]
    for assignment in product(range(2), range(3), range(3), range(4), range(4), range(4)):
        select, lane, issue, *_ = assignment
        extensions = [t for t in range(3) if _satisfies_linear_rows(model, assignment + (t,))]
        expected = [lane if select else issue] if _satisfies_linear_rows(original, assignment) else []
        assert extensions == expected, assignment


def test_partial_hint_does_not_invent_a_ready_time():
    model = _fixture()
    del model.solution_hint.vars[:1]
    del model.solution_hint.values[:1]
    assert share_lane_ready_times(model)["ready_variables"] == 1
    assert list(model.solution_hint.vars) == list(range(1, 6))


def test_rejects_noncomplementary_arms():
    model = _fixture()
    model.constraints[1].enforcement_literal[0] = 0
    before = model.SerializeToString()
    with pytest.raises(ValueError, match="unmatched lane precedence"):
        share_lane_ready_times(model)
    assert model.SerializeToString() == before
