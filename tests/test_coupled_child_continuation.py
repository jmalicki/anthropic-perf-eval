"""Checked packet records can share the child alignment with a continuation."""

import pytest

from collections import Counter

from kernel_build_args import args_to_build_kwargs
from scheduler_rs import build_tick_tock_kernel_ssa
from tests.test_packet_records import _options
from tests.test_paired_anchor_stores import emitted, records, run, shape


def coupled_records(raw, bank_users):
    packets = records(raw, bank_users)
    source = packets[0]
    source["fields"] = [6, 0, 1]
    source["anchor"] |= {"field": 2, "coupled_child": True}
    return packets


@pytest.mark.parametrize("raw", [True, False])
def test_coupled_child_reuses_runtime_alignment(raw, tmp_path):
    options = _options(3, 96 if raw else 176)
    _, _, ordinary = run(options, coupled_records(raw, []), tmp_path / "original.json")
    _, _, forced = run(options, coupled_records(raw, [0, 1]), tmp_path / "coupled.json")
    for group in (0, 1):
        assert shape(forced, group, 3)["load", "vload"] == 16
        child = emitted(forced, group, 4)
        next_visit = emitted(forced, group, 5)
        assert shape(forced, group, 4)["store", "vstore"] == 4
        assert shape(forced, group, 5)["store", "vstore"] == 8
        child_writes = [op for op in child if op["opcode"] == "vstore"]
        next_primary = [op for op in next_visit if op["opcode"] == "vstore"][::2]
        assert [op["srcs"][0] for op in child_writes] == [op["srcs"][0] for op in next_primary]
        child_read = next(op for op in child if op["opcode"] == "vload")
        assert child_read["cycle"] < min(op["cycle"] for op in next_primary)
    for depth in (3, 4, 5):
        assert shape(forced, 2, depth) == shape(ordinary, 2, depth)


def test_coupled_child_refuses_nondisjoint_children():
    packets = coupled_records(True, [0])
    packets[0]["fields"] = [6, 1, 0]
    options = args_to_build_kwargs(**_options(3, 96), packet_records=packets)
    with pytest.raises(ValueError, match="coupled child needs"):
        build_tick_tock_kernel_ssa(**options)


def test_coupled_child_uses_independent_backing(tmp_path):
    source = coupled_records(True, [0, 1])
    source[0]["anchor_banks"][0]["child_offset"] = 24
    _, _, graph = run(_options(3, 96), source, tmp_path / "disjoint.json")
    for group in (0, 1):
        child = emitted(graph, group, 4)
        following = emitted(graph, group, 5)
        assert Counter(op["opcode"] for op in child)["vselect"] == 1
        assert Counter(op["opcode"] for op in following)["vselect"] == 2
        assert Counter(op["opcode"] for op in following)["+"] >= 1
        child_load = next(op for op in child if op["opcode"] == "vload")
        continuation = next(op for op in following if op["opcode"] == "vload")
        assert child_load["srcs"] != continuation["srcs"]


def test_coupled_child_rejects_partially_overlapping_leases():
    source = coupled_records(True, [0])
    source[0]["anchor_banks"][0]["child_offset"] = 8
    options = args_to_build_kwargs(**_options(3, 96), packet_records=source)
    with pytest.raises(ValueError, match="overlaps another memory observer"):
        build_tick_tock_kernel_ssa(**options)
