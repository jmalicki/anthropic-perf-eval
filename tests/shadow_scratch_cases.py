from dataclasses import replace
from itertools import product

import pytest

from scripts.kernel_lift import scratch_edges
from scripts.research.physical_operand_sharing import instruction_sha
from scripts.research.retiming_price_certificate import Certificate, Graph, Price, minimum_price_clocks, verify
from scripts.research.scratch_order_cut import decode
from scripts.research.scratch_version_layout import ScratchLayout, allocate, verify_versions
from scripts.research.scratch_window_release import release_window
from scripts.research.shadow_scratch import (
    _logical_operands,
    allocate_shadow,
    check_edges,
    layout_for_clocks,
    ordered_layout_for_clocks,
    place_clock_vector,
)


def test_recovers_exact_minimum_price_and_full_precedence():
    graph = Graph([0, 1, 2], [{"alu": 1}] * 3, [[], [(0, 1)], [(0, 0)]], {"alu": 2})
    cert = Certificate(4, 3, 3, (Price("alu", 0, 1, 7), Price("alu", 2, 4, 4)))
    result, ticks = minimum_price_clocks(graph, cert)

    def price(times):
        return sum(row.weight for tick in times for row in cert.prices if row.start <= tick < row.stop)

    expected = min(price(t) for t in product(range(4), repeat=3) if t[0] + 1 <= t[1] and t[0] <= t[2])
    assert ticks is not None and ticks[0] + 1 <= ticks[1] and ticks[0] <= ticks[2]
    assert price(ticks) == expected == result.minimum_priced_work
    assert result == verify(graph, cert)


def test_shadow_hull_keeps_clock_that_uniform_gap_misses():
    source = [
        {"load": [["const", 0, 17], ["const", 1, 21]]},
        {"load": [["const", 0, 42]]},
        {"load": [["const", 0, 93]]},
    ]
    clocks = [0, 0, 2, 1]
    scratch = ScratchLayout(source, 2)
    ordinary = scratch.lower(allocate(scratch, 2))
    with pytest.raises(ValueError, match="alternate clock violates"):
        check_edges(scratch_edges(decode(ordinary, split_binary=False))[0], clocks)
    with pytest.raises(ValueError, match="no physical scratch placement"):
        allocate(scratch, 2, reuse_gap=1)

    allocation = layout_for_clocks(scratch, decode(source, split_binary=False), clocks, 2)
    recolored = scratch.lower(allocation)
    verify_versions(source, recolored, 2, 2)
    check_edges(scratch_edges(decode(recolored, split_binary=False))[0], clocks)


def test_paired_order_keeps_original_layout_when_lifetime_hulls_overlap():
    tape = [
        {"load": [["const", 0, 17]]},
        {"flow": [["add_imm", 1, 0, 1]]},
        {"load": [["const", 0, 23]]},
    ]
    ops = decode(tape, split_binary=False)
    scratch = ScratchLayout(tape, 2)
    clocks = [3, 4, 5]
    with pytest.raises(ValueError, match="no physical scratch placement"):
        layout_for_clocks(scratch, ops, clocks, 2)
    assignment, stats = ordered_layout_for_clocks(scratch, ops, clocks, 2)
    assert scratch.lower(assignment) == tape
    assert stats == {"conflicting_reuses": 0, "movable_components": 0, "moved_components": 0}


def test_paired_clock_recolor_physically_separates_reversed_writers():
    source = {
        "forest_height": 3,
        "batch_size": 8,
        "rounds": 2,
        "instrs": [
            {"load": [["const", 100, 17]]},
            {"load": [["const", 100, 23]]},
            {"flow": [["add_imm", 104, 100, 1]]},
        ],
    }
    clocks = [2, 0, 1]
    output, report = place_clock_vector(source, clocks)
    assert report["moved_components"] == 1
    assert report["source_word_reads"] == 1
    assert output["instrs"][0]["load"][0][1] != output["instrs"][1]["load"][0][1]
    assert output["instrs"][1]["load"][0][1] == output["instrs"][2]["flow"][0][2]
    with pytest.raises(ValueError, match="before its write"):
        place_clock_vector(source, [2, 1, 0])


def test_paired_clock_recolor_preserves_charged_empty_engine_keys():
    source = {
        "forest_height": 3,
        "batch_size": 8,
        "rounds": 2,
        "instrs": [
            {"alu": []},
            {},
            {"store": [], "load": [["const", 3, 7]]},
        ],
    }
    output, report = place_clock_vector(source, [2])
    assert output["instrs"] == source["instrs"]
    assert report["source_cycles"] == 2
    assert report["source_bundle_count"] == 3
    with pytest.raises(ValueError, match="bundle engines"):
        verify_versions(source["instrs"], [{}, {}, source["instrs"][-1]], 4, 4)


def test_window_release_finds_a_physical_renaming_for_an_artificial_waw():
    source = {
        "forest_height": 3,
        "batch_size": 8,
        "rounds": 2,
        "instrs": [
            {"load": [["const", 0, 7]]},
            {"flow": [["add_imm", 2, 0, 2]]},
            {"flow": [["add_imm", 3, 0, 3]]},
            {"load": [["const", 2, 11]]},
        ],
    }
    cutoffs = [
        {"operations": [2], "at_or_before": True, "tick": 1},
        {"operations": [3], "at_or_before": True, "tick": 2},
    ]
    clocks, report = release_window(
        source, [0, 1, 1, 2], anchor=1, stop=2, horizon=4, radius=3, resource="flow", cutoffs=cutoffs
    )
    assert clocks == [0, 2, 1, 2]
    assert report["targets"] == (1,)
    assert report["original_work"] == 2
    assert report["recolored_work"] == report["capacity"] == 1
    _, placement = place_clock_vector(source, clocks)
    assert placement["moved_components"] == 1
    source["instrs"].append({"load": [["const", 20, 11]]})
    cutoffs.append({"operations": [4], "at_or_before": True, "tick": 2})
    with pytest.raises(ValueError, match="seed is outside the requested issue scope"):
        release_window(
            source, [0, 1, 1, 2, 3], anchor=1, stop=2, horizon=4, radius=3, resource="flow", cutoffs=cutoffs
        )


def test_preserves_temporal_memory_precedence_and_all_scratch_reads():
    source = {
        "forest_height": 3,
        "batch_size": 8,
        "rounds": 2,
        "instrs": [
            {"load": [["const", 0, 11], ["const", 1, 99]]},
            {"store": [["store", 0, 1]]},
            {"load": [["load", 2, 0]]},
            {},
        ],
    }
    cert = Certificate(3, 3, 3, (Price("load", 2, 3, 4),))
    output, receipt = allocate_shadow(source, cert, compare=(cert,))
    assert len(output["instrs"]) == 4
    assert receipt["clock"] == [0, 0, 1, 2]
    assert receipt["memory_edges"] >= 1
    assert receipt["source_word_reads"] == 3


def test_rejects_ambiguous_benchmark_shape_and_malformed_instructions():
    cert = Certificate(1, 1, 1, ())
    source = {"forest_height": 3, "batch_size": 8, "instrs": [{"load": [["const", 0, 9]]}]}
    with pytest.raises(ValueError, match="rounds must be an integer"):
        allocate_shadow(source, cert)
    source.update(rounds=2, n_nodes=17)
    with pytest.raises(ValueError, match="n_nodes must agree"):
        allocate_shadow(source, cert)
    del source["n_nodes"]
    source["instrs"][0]["load"][0].append(123)
    with pytest.raises(ValueError, match="invalid instruction"):
        allocate_shadow(source, cert)


def test_reaching_word_replay_uses_operand_order_not_sorted_physical_addresses():
    original = [
        {"load": [["const", 0, 4], ["const", 1, 7]]},
        {"alu": [["-", 2, 1, 0]]},
    ]
    recolored = [
        {"load": [["const", 1, 4], ["const", 0, 7]]},
        {"alu": [["-", 2, 0, 1]]},
    ]
    old = [replace(op, reads=sorted(op.reads)) for op in decode(original, split_binary=False)]
    new = [replace(op, reads=sorted(op.reads)) for op in decode(recolored, split_binary=False)]
    assert _logical_operands(old, 3) == _logical_operands(new, 3)


def test_recolored_tape_keeps_previous_postpass_only_as_parent_lineage():
    source = {
        "forest_height": 3,
        "batch_size": 8,
        "rounds": 2,
        "instrs": [{"load": [["const", 100, 17]]}, {"load": [["const", 100, 21]]}],
    }
    parent_sha = instruction_sha(source)
    source["physical_postpass"] = {"result_instruction_sha256": parent_sha}
    output, report = allocate_shadow(source, Certificate(2, 0, 0, ()), reuse_gap=2)
    assert report["parent_physical_postpass"] == {"result_instruction_sha256": parent_sha}
    assert "physical_postpass" not in output
    assert source["physical_postpass"]["result_instruction_sha256"] == parent_sha
    assert report["parent_instruction_sha256"] == parent_sha
    assert report["result_instruction_sha256"] == instruction_sha(output) != parent_sha
