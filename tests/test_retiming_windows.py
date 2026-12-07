import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from scripts.kernel_lift import Graph, KOp, asap, check_schedule, condense, heights
from scripts.reschedule_kernel import capacity_window_floor
from scripts.research.retiming_windows import mandatory_window_floor, verify_mandatory_window_proof


def test_windows_raise_bound_and_propagate_between_engines():
    graph = _two_engines()
    plain = _floor(graph, 7)
    assert (plain["bound"], plain["engine"]) == (6, "flow")
    assert verify_mandatory_window_proof(graph, plain) == 6
    proved = _floor(graph, 7, propagate=True)
    assert (proved["target"], proved["bound"], proved["engine"]) == (6, 7, "load")
    assert (proved["first_tick"], proved["last_tick"]) == (4, 4)
    assert ([row["engine"] for row in proved["propagation"][0]]) == ["flow"]
    assert verify_mandatory_window_proof(graph, proved) == 7

    corrupt = deepcopy(proved)
    corrupt["propagation"][0][0]["cutoffs"][0]["tick"] += 1
    with pytest.raises(ValueError, match="cutoff does not follow"):
        verify_mandatory_window_proof(graph, corrupt)


@pytest.mark.parametrize("target,bound", [(0.5, 1.5), (0.0, 1.0), (True, 2), (-1, 0), (0, 1.0), (0, True)])
def test_window_proof_requires_nonnegative_integer_horizon_and_integer_bound(target, bound):
    graph = _graph(["flow"], [])
    valid = dict(target=0, bound=1, empty_operation=0, earliest=0, latest=-1)
    assert verify_mandatory_window_proof(graph, valid) == 1
    malformed = dict(valid, target=target, bound=bound, latest=target - 1)
    with pytest.raises(ValueError, match="invalid window"):
        verify_mandatory_window_proof(graph, malformed)


def test_window_proof_requires_integer_clock_fields():
    graph = _two_engines()
    proof = _floor(graph, 7, propagate=True)
    assert verify_mandatory_window_proof(graph, proof) == 7
    for keys in [
        ("first_tick",),
        ("last_tick",),
        ("propagation", 0, 0, "first_tick"),
        ("propagation", 0, 0, "last_tick"),
        ("propagation", 0, 0, "cutoffs", 0, "tick"),
        ("operations", 0, "head"),
        ("operations", 0, "tail"),
    ]:
        malformed = deepcopy(proof)
        row = malformed
        for key in keys[:-1]:
            row = row[key]
        field = keys[-1]
        row[field] = float(row[field])
        with pytest.raises(ValueError, match=f"{field} must be an integer"):
            verify_mandatory_window_proof(graph, malformed)

    single = _graph(["flow"], [])
    for field, value in [("earliest", 0.0), ("latest", -1.0)]:
        malformed = dict(target=0, bound=1, empty_operation=0, earliest=0, latest=-1)
        malformed[field] = value
        with pytest.raises(ValueError, match=f"{field} must be an integer"):
            verify_mandatory_window_proof(single, malformed)


def test_shiftable_vector_can_escape_the_apparent_window():
    graph = _vector_choice()
    false_if_flexible = _floor(graph, 3)
    assert false_if_flexible["bound"] == 4
    assert _floor(graph, 3, shiftable={7}, propagate=True) is None
    with pytest.raises(ValueError, match="unsupported operation"):
        verify_mandatory_window_proof(graph, false_if_flexible, shiftable={7})


def test_fixed_issue_domains_skip_saturated_window_search(monkeypatch):
    from scripts.research import retiming_windows

    def unexpected_search(jobs, capacity):
        pytest.fail(f"enumerated windows for {len(jobs)} fixed jobs on capacity {capacity}")

    monkeypatch.setattr(retiming_windows, "saturated_windows", unexpected_search)
    graph = _graph(["flow"] * 8, [(i, i + 1, 1) for i in range(7)])
    assert _floor(graph, 8, propagate=True) is None


def test_window_uses_each_mandatory_member_of_a_coissue_group():
    graph = _graph(["alu", "flow", "flow", "alu"], [(0, 1, 1), (1, 2, 0), (2, 1, 0), (1, 3, 1)])
    proof = _floor(graph, 3)
    assert proof["bound"] == 4
    assert [member["index"] for member in proof["operations"]] == [1, 2]
    assert verify_mandatory_window_proof(graph, proof) == 4


@pytest.mark.deep
def test_cpsat_window_floors_and_fixed_or_shifted_choices():
    # The Rust and Python OR-Tools runtimes cannot share one process.
    source = Path(__file__).resolve()
    subprocess.run(
        [sys.executable, "-c", "import runpy, sys; runpy.run_path(sys.argv[1], run_name='__main__')", str(source)],
        cwd=source.parents[1],
        check=True,
        timeout=60,
    )


def _graph(engines, edges):
    slots = {
        "alu": ("+", 0, 0, 0),
        "flow": ("add_imm", 0, 0, 0),
        "load": ("const", 0, 0),
        "valu": ("+", 0, 0, 0),
    }
    return Graph(
        [KOp(i, i, engine, slots[engine], [], []) for i, engine in enumerate(engines)],
        {(a, b): delay for a, b, delay in edges},
        0,
        set(),
        {},
    )


def _two_engines():
    # At H=6 jobs 1 and 2 occupy [1, 2] on FLOW. Job 3 is then at 3 or
    # later, so its three LOAD successors all need tick 4 on a two-slot engine.
    return _graph(
        ["alu", "flow", "flow", "flow", "alu", "alu", "alu", "load", "load", "load", "alu"],
        [(0, i, 1) for i in (1, 2, 3)]
        + [(1, 4, 1), (2, 4, 1), (4, 5, 1), (5, 6, 1)]
        + [(3, i, 1) for i in (7, 8, 9)]
        + [(i, 10, 1) for i in (7, 8, 9)],
    )


def _vector_choice():
    return _graph(
        ["alu"] + ["valu"] * 7 + ["flow"],
        [(0, i, 1) for i in range(1, 8)] + [(i, 8, 1) for i in range(1, 8)],
    )


def _floor(graph, horizon, *, shiftable=frozenset(), propagate=False):
    groups = condense(graph)
    heads, tails = asap(graph, groups), heights(graph, groups)
    lower = max(a + b for a, b in zip(heads, tails, strict=True))
    return mandatory_window_floor(
        graph, groups, heads, tails, shiftable, set(), lower=lower, horizon=horizon, propagate=propagate
    )


def _solve_cases():
    from scripts.reschedule_kernel import cpsat, emit, greedy

    graph = _two_engines()
    hint = greedy(graph)
    one_sided = capacity_window_floor(graph, asap(graph), heights(graph), set())
    assert one_sided["bound"] == 5
    for mode in ({}, {"use_mandatory_window_floor": True}, {"propagate_mandatory_windows": True}):
        result, shifted, info = cpsat(graph, hint, 1, 30, workers=1, log=False, **mode)
        assert info["status"] == "OPTIMAL"
        assert info["bound"] == info["objective"] == 7
        assert not shifted and not check_schedule(graph, result)
    result, _, info = cpsat(
        graph, hint, 1, 30, workers=1, log=False, target_horizon=6, propagate_mandatory_windows=True
    )
    assert result is None and info["status"] == "INFEASIBLE"
    assert (info["bound"], info["proof_source"], info["deterministic_time"]) == (7, "mandatory_window", 0)
    assert verify_mandatory_window_proof(graph, info["mandatory_window_floor"]) == 7

    graph = _vector_choice()
    result, shifted, info = cpsat(
        graph,
        [0] + [1] * 7 + [2],
        1,
        30,
        workers=1,
        log=False,
        valu_shift=True,
        target_horizon=3,
        propagate_mandatory_windows=True,
    )
    assert info["status"] == "OPTIMAL"
    assert info["bound"] == info["objective"] == 3
    assert len(shifted) == 1 and result == [0] + [1] * 7 + [2]
    assert {engine: len(slots) for engine, slots in emit(graph, result, shifted)[1].items()} == {"alu": 8, "valu": 6}
    assert info["mandatory_window_floor"] is None


if __name__ == "__main__":
    _solve_cases()
