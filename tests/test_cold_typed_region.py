import pytest

from scripts.research.cold_typed_region import audit, compile_region, export_graph


@pytest.mark.parametrize("header", [7, 8])
def test_two_group_cold_ports_packets_branches_and_frame(header):
    emitted = compile_region(2, header)
    result = audit(emitted, 2, header, 7)
    assert result["ports"]["prehash"] == 256
    assert result["ports"]["d10-raw"] == result["effects"]["raw_d10_loads"] == 16
    assert result["effects"]["versioned_packet_reloads"] == 32
    assert result["effects"]["indirect_targets_checked"] == 8
    graph = export_graph(emitted, 2, header)
    assert len(graph["indexed_branches"]) == len(graph["join_outputs"]) == 8
    assert all(len(word["case_writers"]) == 64 for join in graph["join_outputs"] for word in join["ports"])


def test_case_target_must_match_the_actual_canonical_pair():
    emitted = compile_region(2, 8)
    tick, engine, index = next(iter(emitted.branches))
    emitted.program[tick][engine][index] = ("jump_indirect", 0)
    with pytest.raises(ValueError, match="different canonical pair"):
        audit(emitted, 2, 8, 7)
