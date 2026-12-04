"""Verify both guard polarities and a deliberately unprovable representative."""

from itertools import product

from ortools.sat import cp_model_pb2 as pb

from census import NATIVE, prefix_form, representative
from endpoint import Issue, read_model


def check_two_modes():
    model = pb.CpModelProto()
    for i in range(4):
        model.variables.add(name=f"v{i}", domain=[0, 3] if i != 3 else [0, 1])
    issues = [
        Issue(7, "cumul_valu", 1, 3, 0, 3),
        Issue(8, "cumul_valu", 2, ~3, 0, 3),
    ]
    same_mode_guard = {1: {3: {(0, 0)}}, 2: {~3: {(0, 0)}}}
    assert representative(issues, {}, same_mode_guard, {}, model.variables) == (0, {7: (0, 3), 8: (0, ~3)})
    wrong_mode_guard = {1: {~3: {(0, 0)}}, 2: {3: {(0, 0)}}}
    assert representative(issues, {}, wrong_mode_guard, {}, model.variables) is None

    cases = 0
    for clock, left, right, lit, width in product(range(4), range(4), range(4), range(2), range(1, 4)):
        active = left if lit else right
        if active < clock:
            continue
        cases += 1
        assert 8 * (active < width) <= 8 * (clock < width)
    assert cases == 240


def check_source_binding():
    target = pb.CpModelProto(name="other")
    target.variables.add(name="different", domain=[1, 1])
    # The model's source variables, source rows and objective must agree.
    altered = pb.CpModelProto()
    altered.variables.add(name="original", domain=[0, 1])
    try:
        prefix_form(target, altered.SerializeToString(), 14, optimistic=True)
    except ValueError as error:
        assert "target differs" in str(error)
    else:
        raise AssertionError("unbound target accepted")


def check_native():
    raw = read_model(NATIVE / "native-control.pb.gz")
    model = pb.CpModelProto.FromString(raw)
    _, stats = prefix_form(model, raw, 14, optimistic=True)
    assert stats["represented_groups"] == 241 and stats["exact_fallback_groups"] == 0
    assert stats["hinted_lanes"] == 638
    assert (stats["new_variables"], stats["new_rows"]) == (1080, 2159)


if __name__ == "__main__":
    check_two_modes()
    check_source_binding()
    check_native()
