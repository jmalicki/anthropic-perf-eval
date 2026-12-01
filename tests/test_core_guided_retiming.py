from scripts.kernel_lift import Graph
from scripts.research import core_guided_retiming as retiming
from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape, retime
from verification.memory_alias import KOp, MemLayout


def test_core_requires_a_later_tick_and_releases_only_its_supported_limit():
    # B's producer pins its earliest tick at 1. C and its consumer must both
    # advance a tick under horizon 3, so B must vacate FLOW tick 1.
    ops = [KOp(i, tick, engine, []) for i, (tick, engine) in enumerate(
        [(0, "load"), (1, "flow"), (2, "flow"), (3, "alu")])]
    graph = Graph(ops, {(0, 1): 1, (0, 2): 1, (2, 3): 1}, 0, set(), {})
    schedule, rounds = retime(graph, 3, (1, 0), (2, 1), seconds=2)
    assert schedule == [0, 2, 1, 2]
    assert [r["status"] for r in rounds] == ["INFEASIBLE", "OPTIMAL"]
    assert ([1], "later", 1, 2) in [(s["members"], s["side"], s["bound"], s["next_bound"])
                                      for s in rounds[0]["support"]]
    assert rounds[1]["later_shifts"] == {0: 3, 1: 1}


def test_core_can_release_an_earlier_limit():
    ops = [KOp(0, 0, "load", []), KOp(1, 3, "flow", []), KOp(2, 4, "alu", [])]
    graph = Graph(ops, {(0, 1): 1, (1, 2): 1}, 0, set(), {})
    schedule, rounds = retime(graph, 3, (1, 0), (2, 1), seconds=2)
    assert schedule == [0, 1, 2]
    assert rounds[0]["status"] == "INFEASIBLE"
    assert rounds[0]["support"]
    assert all(s["side"] == "earlier" for s in rounds[0]["support"])


def test_hard_horizon_failure_has_empty_core():
    code = [{"load": [["const", 1, 7]]}, {"alu": [["+", 2, 1, 1]]}]
    graph = lift_tape(code, [MemLayout()])
    schedule, rounds = retime(graph, 1, (1, 0), (2, 1), seconds=2)
    assert schedule is None
    assert rounds[0]["status"] == "INFEASIBLE"
    assert rounds[0]["support"] == []
    assert len(rounds) == 1


def test_lift_retains_lane_war_and_memory_forwarding():
    code = [
        {"load": [["const", 1, 100], ["const", 9, 42]]},
        {"valu": [["vbroadcast", 8, 0]], "store": [["store", 1, 9]]},
        {"load": [["load", 2, 1]]},
    ]
    graph = lift_tape(code, [MemLayout()])
    i = {op.slot[0]: op.index for op in graph.ops if op.slot[0] != "const"}
    assert graph.edges[i["store"], i["vbroadcast"]] == 0
    assert graph.edges[i["store"], i["load"]] == 1
    assert graph.memory[i["store"], i["load"]] == 1


def test_unknown_retries_the_same_windows_without_widening(monkeypatch):
    class UnknownSolver:
        wall_time = 0

        def status_name(self, status):
            return "UNKNOWN"

    calls = []

    def timeout(search, seconds, workers):
        calls.append((list(search.model.proto.assumptions), seconds, workers))
        return UnknownSolver(), retiming.cp_model.UNKNOWN

    monkeypatch.setattr(retiming, "solve", timeout)
    graph = Graph([KOp(0, 1, "alu", [])], {}, 0, set(), {})
    schedule, rounds = retime(graph, 3, (1, 0), (2, 1), seconds=2, retry_workers=4)
    assert schedule is None
    assert len(calls) == 2 and calls[0][0] and calls[1] == ([], 2, 4)
    assert [r["status"] for r in rounds] == ["UNKNOWN", "UNKNOWN"]
    assert [r["later_shifts"] for r in rounds] == [{0: 1}, {0: 1}]
    assert all("support" not in r for r in rounds)


def test_both_layouts_union_memory_conflicts():
    code = [
        {"load": [["const", 1, 4], ["const", 2, 8]]},
        {"load": [["load", 3, 1]], "store": [["store", 2, 0]]},
        {"load": [["load", 4, 3]]},
    ]
    assert lift_tape(code, [MemLayout()]).memory == {}
    graph = lift_tape(code, [MemLayout(), ExtendedHeader()])
    store = next(op.index for op in graph.ops if op.engine == "store")
    last_load = graph.ops[-1].index
    assert graph.memory == {(store, last_load): 1}


def test_cut_core_exposes_an_overload_then_returns_to_full_capacity():
    ops = [KOp(i, tick, engine, []) for i, (tick, engine) in enumerate(
        [(0, "load"), (1, "flow"), (2, "flow"), (3, "alu")])]
    graph = Graph(ops, {(0, 1): 1, (0, 2): 1, (2, 3): 1}, 0, set(), {})
    schedule, rounds = retime(graph, 3, (1, 0), (2, 1), seconds=2,
                              capacity_cut=(1, 2), focus_cut=True, check_cut_core=True)
    assert schedule == [0, 2, 1, 2]
    assert [r["mode"] for r in rounds] == ["cut_core", "assumptions"]
    assert [r["capacity_cut"]["demand"]["flow"] for r in rounds] == [2, 1]
    assert rounds[0]["support"][0]["side"] == "later"
    assert rounds[0]["core_verification"]["inclusion_minimal"]
