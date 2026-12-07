from collections import defaultdict

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab._model import load_model, snapshot
from guarded_work import strengthen


def fixture(reverse=False, *, late=False):
    model = cp_model.CpModel()
    goal = model.new_int_var(2, 8, "makespan")
    mode = model.new_bool_var("mode")
    groups = defaultdict(list)
    capacities = {"scalar": 12, "vector": 6, "read": 2, "write": 2, "control": 1}
    weights = {"scalar": 1, "vector": 8, "read": 0, "write": 0, "control": 0}

    def issue(engine, guard=None):
        clock = model.new_int_var(0, 9, "")
        if guard is None:
            interval = model.new_fixed_size_interval_var(clock, 1, "")
        else:
            interval = model.new_optional_fixed_size_interval_var(clock, 1, guard, "")
        groups[engine].append(interval)
        return clock

    ready = issue("read")
    sink = issue("write")
    expensive = ~mode if reverse else mode
    for engine, count, guard in [
        ("scalar", 12, None),
        ("vector", 6, None),
        ("vector", 1, expensive),
        ("control", 1, ~expensive),
    ]:
        previous = None
        for _ in range(count):
            clock = issue(engine, guard)
            if previous is not None:
                model.add(previous <= clock)
            previous = clock
            for row in (model.add(clock >= ready + 1), model.add(sink >= clock + 1)):
                if guard is not None:
                    row.only_enforce_if(guard)
    model.add(goal >= sink + 1)
    if late:
        model.add(issue("vector") >= goal)  # This issue may execute after the objective.
    for name, capacity in capacities.items():
        model.add_cumulative(groups[name], [1] * len(groups[name]), capacity).with_name(name)
    model.minimize(goal)
    return snapshot(model), weights, goal.index, mode.index


def optimum(raw, arm, mode, goal, floor=None):
    p = load_model(cp_model_pb2.CpModelProto.FromString(raw))
    if arm is not None:
        p.add(p.get_bool_var_from_proto_index(mode) == arm)
    if floor is not None:
        p.add(p.get_int_var_from_proto_index(goal) >= floor)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = 2
    assert solver.solve(p) == cp_model.OPTIMAL
    return solver.objective_value


def check_arms():
    for reverse in (True, False):
        for late in (True, False):
            raw, weights, goal, mode = fixture(reverse, late=late)
            result, receipt = strengthen(raw, weights=weights, startup=1, drain=1, budget=0.2)
            assert receipt["added"] and receipt["floor"] == 3
            assert dict(receipt["signed_coefficients"]) == {goal: -60, mode: -8 if reverse else 8}
            assert receipt["charged_issues"] == 19
            source, new = (cp_model_pb2.CpModelProto.FromString(data) for data in (raw, result))
            assert new.variables == source.variables and new.constraints[:-1] == source.constraints[:]
            for arm in (None, 0, 1):
                expected = 4 if arm is not None and bool(arm) != reverse else 3
                assert optimum(raw, arm, mode, goal) == expected
                assert optimum(raw, arm, mode, goal, receipt["floor"]) == expected
                assert optimum(result, arm, mode, goal) == expected


def check_fallback():
    raw, weights, _, _ = fixture()
    for kwargs in ({"weights": {"absent": 1}}, {"weights": weights, "startup": 8}):
        result, receipt = strengthen(raw, **kwargs)
        assert not receipt["added"] and result == raw
    # An otherwise valid two-tick interval is outside the unit-work proof.
    p = cp_model_pb2.CpModelProto.FromString(raw)
    row = next(row.interval for row in p.constraints if row.HasField("interval"))
    row.size.offset = row.end.offset = 2
    changed = p.SerializeToString()
    result, receipt = strengthen(changed, weights=weights, startup=1, drain=1)
    assert not receipt["added"] and result == changed
    # A positive difference cycle with very wide domains must stop promptly.
    model = load_model(cp_model_pb2.CpModelProto.FromString(raw))
    a = model.new_int_var(0, 10**12, "a")
    b = model.new_int_var(0, 10**12, "b")
    model.add(a >= b + 1)
    model.add(b >= a + 1)
    changed = snapshot(model)
    result, receipt = strengthen(changed, weights=weights, startup=1, drain=1)
    assert result == changed and "update limit" in receipt["reason"]


def check_guarded_projection_cycle():
    model = cp_model.CpModel()
    goal = model.new_int_var(4, 10, "makespan")
    x = model.new_int_var(1, 8, "issue")
    y, z = (model.new_int_var(-(10**12), 10**12, name) for name in ("y", "z"))
    flag = model.new_bool_var("guard")
    for after, before in [(x, y), (y, z), (z, y)]:
        model.add(after >= before + 1).only_enforce_if(flag)
    model.add(goal >= x + 1)
    unit = model.new_fixed_size_interval_var(x, 1, "")
    model.add_cumulative([unit], [1], 1).with_name("port")
    model.minimize(goal)
    raw = snapshot(model)
    result, receipt = strengthen(raw, weights={"port": 1}, startup=3, drain=1)
    assert result == raw and "threshold limit" in receipt["reason"]


if __name__ == "__main__":
    check_guarded_projection_cycle()
    check_arms()
    check_fallback()
