"""Deadline regression for the Python OR-Tools child process."""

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
        ResponseProto=lambda: SimpleNamespace(wall_time=wall, deterministic_time=1.1),
    )
    monkeypatch.setattr(cp_model, "CpSolver", lambda: solver)
    graph = kernel_lift.lift([{"load": [["const", 0, 1]]}])
    _, _, info = reschedule_kernel.cpsat(graph, [0], 1.0, 10.0, workers=1, log=False)
    assert info["stop"] == expected
    assert info["hit_wall_clock"] == (expected == "wall-clock backstop")
    assert info["deterministic_time"] == 1.1
