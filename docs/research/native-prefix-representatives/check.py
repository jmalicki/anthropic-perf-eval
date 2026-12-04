"""Verify both guard polarities and a deliberately unprovable representative."""

from itertools import product

from ortools.sat import cp_model_pb2 as pb

from census import NATIVE, add_direct_work, add_earliest_work, prefix_form, representative
from endpoint import Issue, read_model
from scripts.research.cpsat_schedule_crossover import verify_assignment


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


def check_earliest_straddles():
    for before, mode, vector in product(range(9), range(2), (13, 14)):
        model = pb.CpModelProto()
        clocks = [13] * before + [14] * (8 - before)
        for i, (name, domain, value) in enumerate(
            [(f"lane_{i}", [13, 14], tick) for i, tick in enumerate(clocks)]
            + [("vector", [13, 14], vector), ("shift", [0, 1], mode), ("makespan", [20, 20], 20)]
        ):
            model.variables.add(name=name, domain=domain)
            model.solution_hint.vars.append(i)
            model.solution_hint.values.append(value)
        model.objective.vars.append(10)
        model.objective.coeffs.append(1)
        model.objective.scaling_factor = 1
        issues = [Issue(i, "cumul_alu", i, 9, 13, 14) for i in range(8)]
        issues.append(Issue(8, "cumul_valu", 8, ~9, 13, 14))
        count, stats = add_earliest_work(model, model, issues, 14)
        assert stats["represented_groups"] == 1
        values = list(model.solution_hint.values)
        assert len(values) == len(model.variables)
        actual = before if mode else 8 * (vector < 14)
        estimated = 8 * (actual > 0)
        assert values[count] == estimated >= actual
        assert stats["hint_straddle_overcount_lanes"] == estimated - actual
        verify_assignment(model, values)
        ports = {}
        direct, _ = add_direct_work(model, issues, 14, ports=ports)
        values = list(model.solution_hint.values)
        assert values[direct] == actual
        assert sum(values[i] * k for i, k in ports["cumul_alu"]) == (before if mode else 0)
        assert sum(values[i] * k for i, k in ports["cumul_valu"]) == int(not mode and vector < 14)
        verify_assignment(model, values)


def check_source_binding():
    target = pb.CpModelProto(name="other")
    target.variables.add(name="different", domain=[1, 1])
    # The model's source variables, source rows and objective must agree.
    altered = pb.CpModelProto()
    altered.variables.add(name="original", domain=[0, 1])
    try:
        prefix_form(target, altered.SerializeToString(), 14, form="first-write")
    except ValueError as error:
        assert "target differs" in str(error)
    else:
        raise AssertionError("unbound target accepted")


def check_native():
    raw = read_model(NATIVE / "native-control.pb.gz")
    model = pb.CpModelProto.FromString(raw)
    _, stats = prefix_form(model, raw, 14, form="first-write")
    assert stats["represented_groups"] == 241 and stats["exact_fallback_groups"] == 0
    assert stats["hinted_lanes"] == 638
    assert (stats["new_variables"], stats["new_rows"]) == (1080, 2159)


if __name__ == "__main__":
    check_two_modes()
    check_earliest_straddles()
    check_source_binding()
    check_native()
