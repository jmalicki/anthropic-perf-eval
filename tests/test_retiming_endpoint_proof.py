"""Independent physical load/store control for endpoint-window propagation."""

from dataclasses import replace
from itertools import product

import pytest

import problem
from scripts.kernel_lift import Graph, asap, check_schedule, condense, heights, scratch_edges
from scripts.research.retiming_endpoint_proof import prune_endpoints, verify_endpoint_proof
from scripts.research.scratch_order_cut import decode
from scripts.reschedule_kernel import emit
from upstream.tests import frozen_problem


def fixture():
    # Load input words 0 and 1, copy them to 3 and 4, and clear word 2.
    original = [
        {"load": [("const", 0, 0)]},
        {"load": [("const", 1, 3)]},
        {"flow": [("add_imm", 2, 0, 0)]},
        {"load": [("load", 3, 2)]},
        {"store": [("store", 1, 3)]},
        {"load": [("const", 4, 4)]},
        {"flow": [("add_imm", 5, 0, 1)]},
        {"load": [("load", 6, 5)]},
        {"store": [("store", 4, 6)]},
        {"flow": [("add_imm", 7, 0, 2)]},
        {"store": [("store", 7, 0)]},
    ]
    ops = decode(original, split_binary=False)
    edges, raw = scratch_edges(ops)
    return Graph(ops, edges, 0, raw, {})


def domains(graph, horizon):
    groups = condense(graph)
    return asap(graph, groups), [horizon - tail for tail in heights(graph, groups)]


def test_feasible_endpoint_cut_retains_both_machine_schedules():
    graph = fixture()
    known = [0, 0, 1, 2, 3, 1, 2, 3, 4, 3, 4]
    assert not check_schedule(graph, known)
    initial_low, initial_high = domains(graph, 5)
    assert (initial_low[9], initial_high[9]) == (1, 3)
    low, high, stats = prune_endpoints(graph, initial_low, initial_high)
    assert "conflict" not in stats and stats["lower_cuts"] >= 2
    assert (low[9], high[9]) == (3, 3)
    assert all(a <= t <= b for a, t, b in zip(low, known, high, strict=True))
    feasible = [
        dates
        for dates in product(*(range(a, b + 1) for a, b in zip(initial_low, initial_high, strict=True)))
        if not check_schedule(graph, dates)
    ]
    assert feasible and all(all(a <= t <= b for a, t, b in zip(low, dates, high, strict=True)) for dates in feasible)
    for isa in (problem, frozen_problem):
        machine = isa.Machine([11, 23, 17, 0, 0], emit(graph, known), isa.DebugInfo({}))
        machine.enable_debug = machine.enable_pause = False
        machine.run()
        assert machine.cycle == 5 and machine.mem == [11, 23, 0, 11, 23]


def test_conflict_verification_and_bounded_fallback():
    graph = fixture()
    low, high = domains(graph, 4)
    steps = []
    _, _, stats = prune_endpoints(graph, low, high, proof=steps)
    verify_endpoint_proof(graph, 4, steps, stats["conflict"])
    side, i, tick, *claim = steps[0]
    with pytest.raises(ValueError, match="current endpoint"):
        verify_endpoint_proof(graph, 4, [(side, i, tick + 1, *claim), *steps[1:]], stats["conflict"])
    n = next(n for n, row in enumerate(steps) if row[3] == "flow")
    with pytest.raises(ValueError, match="fits engine capacity"):
        verify_endpoint_proof(graph, 4, [*steps[:n], (*steps[n][:4], 0, 3), *steps[n + 1 :]], stats["conflict"])
    assert prune_endpoints(graph, low, high, max_probes=0)[:2] == (low, high)
    assert prune_endpoints(graph, low, high, max_probe_jobs=0)[2]["stopped"] == "probe_budget"
    assert prune_endpoints(graph, low, high, max_relaxations=0)[2]["stopped"] == "path_budget"
    cyclic = replace(graph, edges=graph.edges | {(10, 0): 0})
    assert prune_endpoints(cyclic, low, high)[2]["stopped"] == "unsupported"
