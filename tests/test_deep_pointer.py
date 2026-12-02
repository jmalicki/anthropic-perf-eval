"""Exercise carried gathers at both ends of the leaf range."""

import json
import random

import pytest

import problem as local
from kernel_build_args import args_to_build_kwargs
from scheduler_rs import build_tick_tock_kernel_ssa
from upstream.tests import frozen_problem as upstream


@pytest.mark.parametrize(
    "mode,isa",
    [
        ("window", upstream),
        ("window", local),
        ("scalar", upstream),
        ("scalar", local),
        ("window-flow", upstream),
        ("window-flow", local),
        ("window-flow-choice", local),
        ("mixed-terminal", upstream),
        ("mixed-terminal", local),
        ("mixed-terminal-adjusted-tree", upstream),
        ("mixed-terminal-adjusted-tree", local),
        ("mixed-terminal-adjusted-copy", upstream),
        ("mixed-terminal-adjusted-copy", local),
        ("window-7", upstream),
        ("window-8", local),
    ],
)
def test_pointer_chain_covers_leaf_boundaries_and_wrap(tmp_path, mode, isa):
    height, batch, rounds = 4, 16, 9
    rng = random.Random(2721)
    tree = isa.Tree(height, [rng.getrandbits(32) for _ in range(31)])
    representatives = {}
    for _ in range(1_000):
        initial = rng.getrandbits(32)
        idx, value = 0, initial
        for _ in range(height):
            value = isa.myhash(value ^ tree.values[idx])
            idx = 2 * idx + 1 + (value & 1)
        representatives[idx] = initial
        if {15, 30} <= representatives.keys():
            break
    assert {15, 30} <= representatives.keys()
    inputs = [representatives[15], representatives[30]] * (batch // 2)
    memory = isa.build_mem_image(tree, isa.Input([0] * batch, inputs, rounds))
    research_header = {"window-7": 7, "window-8": 8}.get(mode)
    mixed = mode.startswith("mixed-terminal")
    choice = mode == "window-flow-choice"
    adjusted = mode.startswith("mixed-terminal-adjusted")
    in_place = mode.endswith("adjusted-tree")
    start_count = 2 if mixed else 1
    options = args_to_build_kwargs(
        forest_height=height,
        batch_size=batch,
        rounds=rounds,
        use_greedy=True,
        tree_reduce_max_depth=2,
        index_form="mirrored",
        values_only=True,
        deep_pointer_mode="window" if research_header else ("window-flow" if mixed or choice else mode),
        deep_pointer_prefix=[0, 0, 0, start_count, 0, 0, 0, 0, 0],
        deep_pointer_scalar_payload=[[height, 0]] if mixed else [],
        encoded_gather_depth=height if adjusted else None,
        encoded_gather_in_place=in_place,
        output_json=str(tmp_path / "schedule.json"),
        use_git_sha=False,
    )
    instructions, stats = build_tick_tock_kernel_ssa(
        **(options | {"verbose": False}),
        _deep_pointer_research_header=research_header,
        _select_choice_forms=choice,
    )
    assert not stats["budget_exceeded"]
    assert stats["deep_pointer_available"][3] == 2
    assert sum(stats["deep_pointer_selected"]) == start_count
    assert stats["deep_pointer_start_prefix"][3] == start_count
    assert sum(stats["deep_pointer_start_prefix"]) == start_count
    if choice:
        from verification.kernel_dataflow import check, format_report

        schedule = json.loads((tmp_path / "schedule.json").read_text())
        assert any(
            op["opcode"] == "select_choice"
            and op.get("select_fma_slot_offset") == 0
            and (op.get("source_info") or {}).get("phase") == "branch"
            and (op.get("source_info") or {}).get("round") == 3
            for op in schedule["ssa_ops"]
        )
        report = check(instructions, schedule)
        assert report.ok, format_report(report)
    if mixed:
        schedule = json.loads((tmp_path / "schedule.json").read_text())
        payloads = {0: [], 1: []}
        for op in schedule["ssa_ops"]:
            info = op.get("source_info") or {}
            if info.get("round") == height and info.get("phase") == "tree_access" and op["engine"] == "load":
                payloads[info["group"]].append(op["opcode"])
        other = "load" if adjusted and not in_place else "vload"
        assert payloads == {0: ["load"] * 8, 1: [other] * 8}
    machine = isa.Machine(memory, instructions, isa.DebugInfo({}))
    machine.enable_pause = machine.enable_debug = False
    machine.run()
    expected = list(isa.reference_kernel2(memory.copy(), {}))[-1]
    indices, values = memory[5:7]
    assert machine.mem[:indices] == expected[:indices]
    assert machine.mem[indices:values] == memory[indices:values]
    assert machine.mem[values:] == expected[values:]


def test_standard_build_rejects_header_specializations():
    with pytest.raises(ValueError, match="deep_pointer_mode must be off, window, window-flow, or scalar"):
        args_to_build_kwargs(deep_pointer_mode="window-7")


def test_terminal_payload_refuses_a_nonterminal_group():
    options = args_to_build_kwargs(
        forest_height=4,
        batch_size=16,
        rounds=5,
        use_greedy=True,
        tree_reduce_max_depth=2,
        index_form="mirrored",
        values_only=True,
        deep_pointer_mode="window-flow",
        deep_pointer_scalar_payload=[[3, 0]],
    )
    with pytest.raises(ValueError, match="portable carried leaf visits"):
        build_tick_tock_kernel_ssa(**options)
