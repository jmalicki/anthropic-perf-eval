"""Fixed-tape CP-SAT regressions for the Python OR-Tools child process."""

import pytest

from scripts import kernel_lift, reschedule_kernel


@pytest.mark.parametrize(
    ("status", "wall", "expected"),
    [
        ("FEASIBLE", 10.001, "wall-clock backstop"),
        ("FEASIBLE", 9.999, "dtime"),
        ("OPTIMAL", 10.001, "proof"),
    ],
)
def test_reschedule_uses_raw_wall_and_deterministic_time(monkeypatch, status, wall, expected):
    from types import SimpleNamespace

    from ortools.sat.python import cp_model

    solver = SimpleNamespace(
        parameters=SimpleNamespace(),
        Solve=lambda _model: getattr(cp_model, status),
        StatusName=lambda _status: status,
        ObjectiveValue=lambda: 1.0,
        BestObjectiveBound=lambda: 1.0,
        Value=lambda _var: 0,
        ResponseProto=lambda: SimpleNamespace(wall_time=wall, deterministic_time=1.1, num_branches=0),
    )
    monkeypatch.setattr(cp_model, "CpSolver", lambda: solver)
    graph = kernel_lift.lift([{"load": [["const", 0, 1]]}])
    _, _, info = reschedule_kernel.cpsat(graph, [0], 1.0, 10.0, workers=1, log=False)
    assert info["stop"] == expected
    assert info["hit_wall_clock"] == (expected == "wall-clock backstop")
    assert info["deterministic_time"] == 1.1


def _graph(instructions, edges=None):
    from verification.memory_alias import KOp

    ops = [KOp(i, i, engine, slot, [], []) for i, (engine, slot) in enumerate(instructions)]
    return kernel_lift.Graph(ops, edges or {}, 0, set(), {})


@pytest.mark.parametrize(
    ("fixed", "optional", "scalars", "allow_shift", "cycles", "engine"),
    [
        (0, 14, 0, False, 3, "valu"),
        (0, 14, 0, True, 2, "arithmetic lanes"),
        (0, 15, 0, True, 3, "vector issues"),
        (0, 14, 9, True, 3, "arithmetic lanes"),
        (13, 1, 0, True, 3, "valu"),
    ],
)
@pytest.mark.parametrize("project_shift", [False, True])
def test_sparse_floor_preserves_optional_encoding_optimum(
    fixed, optional, scalars, allow_shift, cycles, engine, project_shift
):
    graph = _graph(
        [("valu", ["multiply_add", 0, 8, 16, 24])] * fixed
        + [("valu", ["+", 0, 8, 16])] * optional
        + [("alu", ["+", 0, 1, 2])] * scalars
    )
    for floor in (False, True):
        schedule, shifted, info = reschedule_kernel.cpsat(
            graph,
            list(range(graph.n)),
            1.0,
            60.0,
            workers=1,
            valu_shift=allow_shift,
            log=False,
            use_capacity_floor=floor,
            project_valu_shift=project_shift,
        )
        assert info["status"] == "OPTIMAL"
        assert info["objective"] == info["bound"] == cycles
        if cycles == 2:
            assert len(shifted) == 2
        for bundle in reschedule_kernel.emit(graph, schedule, shifted):
            assert all(len(slots) <= kernel_lift.CAP[engine] for engine, slots in bundle.items())
        witness = info["capacity_floor"]
        if floor:
            assert witness["bound"] == cycles and witness["engine"] == engine
        else:
            assert witness is None


@pytest.mark.parametrize("side", ["head", "tail"])
def test_sparse_floor_counts_all_members_of_a_zero_lag_component(side):
    latency = 10**9
    edges = {(0, 1): 0, (1, 0): 0}
    edges.update({((5, i) if side == "head" else (i, 5)): latency for i in range(5)})
    graph = _graph([("load", ["const", 0, 1])] * 5 + [("flow", ["add_imm", 0, 0, 1])], edges)
    c = kernel_lift.condense(graph)
    assert c.group[0] == c.group[1]
    witness = reschedule_kernel.capacity_window_floor(
        graph, kernel_lift.asap(graph, c), kernel_lift.heights(graph, c), set()
    )
    assert witness == {
        "bound": latency + 3,
        "side": side,
        "threshold": latency,
        "engine": "load",
        "work": 5,
        "capacity": 2,
    }


def test_floor_above_a_bad_hint_horizon_is_solver_infeasible():
    graph = _graph([("flow", ["add_imm", 0, 0, 1])] * 2)
    schedule, _, info = reschedule_kernel.cpsat(graph, [0, 0], 1.0, 60.0, workers=1, log=False)
    assert schedule is None
    assert info["status"] == "INFEASIBLE"
    assert info["capacity_floor"]["bound"] == 2


def test_projected_shifts_respect_engine_eligibility_and_coissue():
    instructions = (
        [("valu", ["multiply_add", 0, 8, 16, 24])] * 6
        + [("valu", ["^", 32, 40, 48])]
        + [("alu", ["+", 56, 57, 58])] * 4
    )
    # Force the entire component into the same cycle, including the one
    # vector issue which can run on the scalar engine.
    edges = {(i, (i + 1) % len(instructions)): 0 for i in range(len(instructions))}
    graph = _graph(instructions, edges)
    schedule, shifted, info = reschedule_kernel.cpsat(
        graph, [0] * graph.n, 1, 60, workers=1, valu_shift=True, log=False, project_valu_shift=True
    )
    assert info["status"] == "OPTIMAL"
    assert schedule == [0] * graph.n
    assert shifted == {6}
    (bundle,) = reschedule_kernel.emit(graph, schedule, shifted)
    assert len(bundle["valu"]) == 6
    assert len(bundle["alu"]) == 12
    assert bundle["alu"][:8] == [["^", 32 + i, 40 + i, 48 + i] for i in range(8)]


@pytest.mark.parametrize(("fixed", "eligible", "scalar"), [(7, 1, 0), (0, 1, 13), (6, 1, 5)])
def test_each_projected_capacity_can_exclude_a_coissue(fixed, eligible, scalar):
    instructions = (
        [("valu", ["vbroadcast", 0, 32])] * fixed
        + [("valu", ["^", 0, 8, 16])] * eligible
        + [("alu", ["+", 3, 1, 2])] * scalar
    )
    edges = {(i, (i + 1) % len(instructions)): 0 for i in range(len(instructions))}
    graph = _graph(instructions, edges)
    for projected in (False, True):
        _, _, info = reschedule_kernel.cpsat(
            graph,
            [0] * graph.n,
            1,
            60,
            workers=1,
            valu_shift=True,
            log=False,
            use_capacity_floor=False,
            project_valu_shift=projected,
        )
        assert info["status"] == "INFEASIBLE"
