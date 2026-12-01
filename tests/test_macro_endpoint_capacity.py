import pytest

from scripts.research.macro_endpoint_capacity import compare, depths, inspect, path_edges


def test_strict_reader_excludes_last_bundle_and_store_ports_limit_penultimate():
    engines = {f"v{i}": "valu" for i in range(4)} | {f"s{i}": "store" for i in range(4)}
    edges = {(f"v{i}", f"s{i}") for i in range(4)}
    report = inspect(engines, edges, windows=2)
    assert report["strict_successor_arithmetic"] == 32
    assert [row["modeled_max_upper_bound"] for row in report["suffix"]] == [0, 16]


def test_free_reader_proves_order_and_gives_no_store_credit():
    report = inspect({"a": "alu", "future scratch reader": "free"},
                     {("a", "future scratch reader")}, windows=2)
    assert report["start_eligible_arithmetic"] == 1
    assert report["end_eligible_arithmetic"] == 0
    assert report["suffix"][1]["modeled_max_upper_bound"] == 1


def test_opaque_work_fills_combined_windows_only_once():
    report = {
        "modeled_arithmetic": 100,
        "prefix": [{"bundles": 1, "modeled_max_upper_bound": 30}],
        "suffix": [{"bundles": 1, "modeled_max_upper_bound": 50}],
    }
    assert compare(report, cycles=2, opaque=15)["necessary_extra_lanes"] == 20
    assert compare(report, cycles=2, opaque=15)["idle_lower_bound"] == 25
    assert compare(report, cycles=1)["idle_lower_bound"] == 30


def test_projection_only_counts_scratch_edges_of_selected_same_path_sites():
    starting_store = (0, "store", 0)
    address = (1, "alu", 0)
    load = (2, "load", 0)
    late_unselected = (3, "flow", 0)
    word = (*address, 0)
    parents = {
        (*load, 0): ((*starting_store, 0), word),
        (*late_unselected, 0): ((*load, 0),),
    }
    assert path_edges(parents, {starting_store, address, load}) == {(address, load)}


def test_invalid_strict_cycle_rejected():
    with pytest.raises(ValueError, match="cycle"):
        depths({"a": "alu", "b": "alu"}, {("a", "b"), ("b", "a")})
