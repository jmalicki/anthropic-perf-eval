import pytest

from scripts.research.finite_word_memory_edges import receipt


def tape(*bundles):
    return {"forest_height": 3, "batch_size": 8, "rounds": 1, "instrs": list(bundles)}


def test_conditional_store_preserves_all_possible_versions_until_a_definite_write():
    source = tape(
        {"load": [["const", 1, 8], ["const", 2, 9]]},
        {"load": [["load", 3, 1]]},
        {"flow": [["select", 4, 3, 1, 2]]},
        {"store": [["store", 1, 3]]},
        {"store": [["store", 4, 3]]},
        {"load": [["load", 5, 1]]},
        {"store": [["store", 1, 3]]},
        {"load": [["load", 6, 1]]},
    )
    result = receipt(source)
    edges = {(s, d): lag for s, d, lag in result["memory"]}
    assert edges[4, 6] == edges[5, 6] == 1
    assert edges[6, 7] == edges[2, 4] == 0
    assert edges[7, 8] == 1
    assert (4, 8) not in edges and (5, 8) not in edges


def test_overlapping_vector_read_precedes_same_bundle_store_even_in_reverse_engine_order():
    source = tape(
        {"load": [["const", 1, 8], ["const", 2, 15]]},
        {"store": [["store", 2, 1]], "load": [["vload", 16, 1]]},
    )
    assert receipt(source)["memory"] == [[3, 2, 0]]


def test_dual_header_union_includes_alias_in_only_one_layout():
    source = tape(
        {"load": [["const", 1, 4], ["const", 2, 7]]},
        {"load": [["load", 3, 1]]},
        {"store": [["store", 3, 1]]},
        {"load": [["load", 4, 2]]},
    )
    result = receipt(source)
    assert result["layout_edge_counts"] == [1, 0]
    assert result["memory"] == [[3, 4, 1]]


def test_rejects_unbounded_or_overrunning_vector_loads():
    for address in (38, 2**32 - 1):
        with pytest.raises(ValueError, match="in-bounds"):
            receipt(tape({"load": [["const", 1, address]]}, {"load": [["vload", 16, 1]]}))
    with pytest.raises(ValueError, match="in-bounds"):
        receipt(tape({"load": [["const", 1, 8]]}, {"load": [["load", 2, 1]]}, {"load": [["load", 3, 2]]}))
