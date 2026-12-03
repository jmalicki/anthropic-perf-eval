"""Exact max-flow cases run out of process to isolate the OR-Tools binary."""

import hashlib
from itertools import combinations
import json
import sys

import pytest

from scripts.research.scratch_cut_rank import CutNetwork, Graph, Value, from_native, generate_rank, main


def powerset(items):
    return [set(subset) for count in range(len(items) + 1) for subset in combinations(items, count)]


def brute_minimum(graph, before, after):
    scored = []
    for prefix in powerset(list(graph.predecessors)):
        if not set(before) <= prefix or set(after) & prefix:
            continue
        if any(graph.predecessors[op] - prefix for op in prefix):
            continue
        cost = sum(
            v.width
            for v in graph.values
            if (v.live_in or v.defs & prefix) and (v.live_out or (v.defs | v.uses) - prefix)
        )
        scored.append((cost, prefix))
    best = min(cost for cost, _ in scored)
    return set.intersection(*(prefix for cost, prefix in scored if cost == best)), best


def test_exhaustive_cut_minimality_nesting_and_complete_rank():
    operations = (10, 30, 20, 60)
    values = (
        Value(8, frozenset({10, 30}), frozenset({60})),
        Value(4, frozenset({20}), frozenset({60}), live_out=True),
        Value(3, frozenset(), frozenset({20, 30}), live_in=True),
        Value(1, frozenset({30}), frozenset()),
    )
    for edges in powerset(list(combinations(operations, 2))):
        graph = Graph({op: frozenset(p for p, c in edges if c == op) for op in operations}, values)
        network = CutNetwork(graph)
        previous = set()
        for split in range(1, len(operations)):
            before, after = list(operations[:split]), list(operations[split:])
            cut, cost = network.minimum_prefix(before, after)
            assert (cut, cost) == brute_minimum(graph, before, after)
            assert previous <= cut
            previous = cut
        anchors = [60, 10, 20]
        result = generate_rank(graph, list(operations), anchors)
        assert result.anchors == [10, 20, 60]
        graph.check_rank(result.rank)
        for cut in result.cuts:
            before, after = result.anchors[: cut.pinned_anchors], result.anchors[cut.pinned_anchors :]
            expected_prefix, expected_cost = brute_minimum(graph, before, after)
            assert set(result.rank[: cut.prefix_size]) == expected_prefix
            assert cut.modeled_live_words == expected_cost
        by_bucket = [0, *(cut.prefix_size for cut in result.cuts), len(operations)]
        for a, b in zip(by_bucket, by_bucket[1:]):
            assert result.rank[a:b] == sorted(result.rank[a:b], key=operations.index)


def test_invalid_rank_cycles_and_pins_are_explicit():
    graph = Graph({1: frozenset(), 5: frozenset({1})}, ())
    assert CutNetwork(graph).minimum_prefix([1], [5]) == ({1}, 0)
    assert generate_rank(graph, [1, 5], [], step=2).rank == [1, 5]
    with pytest.raises(ValueError, match="exactly once"):
        generate_rank(graph, [1, 1], [1])
    with pytest.raises(ValueError, match="violates a precedence"):
        generate_rank(graph, [5, 1], [1])
    with pytest.raises(ValueError, match="distinct known"):
        generate_rank(graph, [1, 5], [4])
    with pytest.raises(ValueError, match="no predecessor-closed prefix"):
        CutNetwork(graph).minimum_prefix([5], [1])
    with pytest.raises(ValueError, match="has a cycle"):
        Graph({1: frozenset({5}), 5: frozenset({1})}, ()).source_rank()


def native_fixture():
    def op(i, opcode, dest, reads, **extra):
        return dict(
            id=i,
            opcode=opcode,
            dest=dest,
            dep_ids=[],
            cycle=-1,
            srcs=[{"VReg": {"id": rid, "width": width}} for rid, width in reads],
            **extra,
        )

    return {
        "vector_group_lanes": {"100": list(range(101, 109))},
        "ssa_ops": [
            op(1, "vload", "v100_v", [(0, "scalar")]),
            op(2, "const_choice", "v130_s", []),
            op(3, "store", None, [(101, "scalar")], mem_deps=[{"source": 1, "latency": 0}]),
        ],
        "auxiliary_uses": [{"op": 3, "reads": ["v130_s"], "observed": False}],
    }


def test_unplaced_native_alias_and_auxiliary_use_accounting():
    dump = native_fixture()
    graph, diagnostics = from_native(dump)
    assert graph.predecessors[3] == {1, 2}
    values = {v.width: v for v in graph.values if v.width != 1}
    assert values[8].defs == {1} and values[8].uses == {3}
    assert any(v.defs == {2} and v.uses == {3} for v in graph.values)
    assert diagnostics["operations_without_schedule_cycle"] == 3
    assert diagnostics["modeled_vector_groups"] == 1
    assert diagnostics["auxiliary_uses"] == "included"
    dump["vector_group_lanes"]["120"] = list(range(101, 109))
    with pytest.raises(ValueError, match="overlapping"):
        from_native(dump)
    dump["vector_group_lanes"].pop("120")
    dump["ssa_ops"][2]["keep_live"] = ["v130_s"]
    with pytest.raises(ValueError, match="standalone keep_live"):
        from_native(dump)


def test_cli_writes_plain_rank_and_cut_report(tmp_path, monkeypatch):
    fixture, rank, report = (tmp_path / name for name in ("native.json", "rank.json", "report.json"))
    fixture.write_text(json.dumps(native_fixture()))
    monkeypatch.setattr(
        sys,
        "argv",
        ["scratch_cut_rank", str(fixture), "--anchor-stride", "1", "--output", str(rank), "--report", str(report)],
    )
    assert main() == 0
    assert json.loads(rank.read_text()) == [1, 2, 3]
    result = json.loads(report.read_text())
    assert result["operation_count"] == 3
    assert result["input_sha256"] == hashlib.sha256(fixture.read_bytes()).hexdigest()
    assert [cut["modeled_live_words"] for cut in result["cuts"]] == [8, 9]
