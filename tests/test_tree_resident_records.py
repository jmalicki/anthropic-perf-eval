"""Chain part A (docs/research/chain-layout-plan.md): a packet record table resident in tree
memory, overwriting tree words only setup reads and never restoring them. Graded only:
refused under the frame-preserving contract. The 864 layout keeps its depth-7 records so."""

import random

import pytest

from kernel_build_args import args_to_build_kwargs
import problem
from scheduler_rs import build_tick_tock_kernel_ssa
from solver.count_bounds.record_layouts import plans
from tests.test_packet_records import _options
from upstream.tests import frozen_problem

DEPTH, BATCH = 3, 136


def _graded_options():
    # Depths 0-2 from cached selects, 3-4 from the D3 records, 5-6 from the tree-resident
    # D5 records: no round reads a tree word the table overwrites.
    return _options(DEPTH, BATCH) | {
        "memory_contract": "graded",
        "cached_select": "bits",
        "tree_reduce_max_depth": 2,
        # The shaped greedy (as test_packet_records uses at depth 5) keeps scratch in budget.
        "greedy_barriers": "none",
        "greedy_stagger_cycles": 9,
        "greedy_groups_in_flight": 8,
        "pressure_inflation_threshold": 0.95,
    }


def _records(**d5):
    shallow, deep = dict(plans(DEPTH))["anchored/anchor"]
    return [shallow, deep | {"offset": 0, "tree_resident": 0} | d5]


def _replay_values(instructions, options):
    """Only the output values are graded; the tree is not compared."""
    height, batch, rounds = (options[k] for k in ("forest_height", "batch_size", "rounds"))
    for isa in (problem, frozen_problem):
        rng = random.Random(128340)
        tree = isa.Tree(height, [rng.getrandbits(32) for _ in range((1 << (height + 1)) - 1)])
        for _ in range(3):
            data = isa.Input([0] * batch, [rng.getrandbits(32) for _ in range(batch)], rounds)
            memory = isa.build_mem_image(tree, data)
            expected = list(isa.reference_kernel2(memory.copy(), {}))[-1]
            machine = isa.Machine(memory, instructions, isa.DebugInfo({}))
            machine.enable_debug = machine.enable_pause = False
            machine.run()
            values = memory[6]
            assert machine.mem[values:values + batch] == expected[values:values + batch]


def test_tree_resident_records_replay_under_graded():
    options = _graded_options() | {"packet_records": _records()}
    instructions, stats = build_tick_tock_kernel_ssa(**(args_to_build_kwargs(**options) | {"verbose": False}))
    assert not stats["budget_exceeded"]
    _replay_values(instructions, options)


def test_tree_resident_records_refused_under_frame_preserving():
    options = _graded_options() | {"memory_contract": "frame-preserving", "packet_records": _records()}
    with pytest.raises(ValueError, match="memory contract does not allow it"):
        build_tick_tock_kernel_ssa(**args_to_build_kwargs(**options))


def test_refuses_a_level_still_gathered():
    # Without the D3 records, rounds 3-4 gather from words the D5 table overwrites.
    _, deep = dict(plans(DEPTH))["packed/mirrored"]
    options = _graded_options() | {"packet_records": [deep | {"offset": 0, "tree_resident": 0}]}
    with pytest.raises(ValueError, match="still gathers from"):
        build_tick_tock_kernel_ssa(**args_to_build_kwargs(**options))


def test_refuses_a_later_setup_reading_the_overwritten_band():
    shallow, deep = _records()
    options = _graded_options() | {"packet_records": [deep, shallow]}
    with pytest.raises(ValueError, match="list the tree-resident record after it"):
        build_tick_tock_kernel_ssa(**args_to_build_kwargs(**options))


def _chain_options(deep_pointer, flow=False):
    """Chain part B on a small shape: depth-5 records in the tree at a 4-word stride; the
    depth-7 gather (round 7) takes its address from the depth-5 record address."""
    groups = BATCH // 8
    options = _graded_options() | {"forest_height": 8, "rounds": 10}
    options["packet_records"] = _records(stride=4, continue_pointer=True, continue_pointer_flow=flow)
    if deep_pointer:
        options |= {
            "deep_pointer_mode": "window-flow",
            "deep_pointer_prefix": [groups if r == 7 else 0 for r in range(10)],
        }
    return options


@pytest.mark.parametrize("flow", [False, True])
@pytest.mark.parametrize("deep_pointer", [False, True])
def test_chained_address_two_levels_below_replays(deep_pointer, flow):
    options = _chain_options(deep_pointer, flow)
    instructions, stats = build_tick_tock_kernel_ssa(**(args_to_build_kwargs(**options) | {"verbose": False}))
    assert not stats["budget_exceeded"]
    _replay_values(instructions, options)


def test_continue_pointer_needs_a_four_word_stride():
    options = _chain_options(False)
    options["packet_records"] = _records(continue_pointer=True)
    with pytest.raises(ValueError, match="continue_pointer needs"):
        build_tick_tock_kernel_ssa(**args_to_build_kwargs(**options))


def test_r4_overlap_on_anchored_shallow_records():
    """The R4 strided select reads child words 0 and 1; the anchor word is read by ALU ops
    ordered before the next overlapping load, so anchored D3 records are eligible."""
    groups = BATCH // 8
    options = _graded_options() | {
        "packet_records": list(dict(plans(DEPTH))["anchored/anchor"]),
        "packet_strided_selects": [[4, g, 2] for g in range(groups)],
    }
    options["packet_records"][0] = options["packet_records"][0] | {"fields": [2, 0, 1]}
    instructions, stats = build_tick_tock_kernel_ssa(**(args_to_build_kwargs(**options) | {"verbose": False}))
    assert not stats["budget_exceeded"]
    _replay_values(instructions, options)


def test_digit_flow_form_replays():
    options = _chain_options(False)
    options["packet_records"][1] = options["packet_records"][1] | {"digit_flow": True}
    instructions, stats = build_tick_tock_kernel_ssa(**(args_to_build_kwargs(**options) | {"verbose": False}))
    assert not stats["budget_exceeded"]
    _replay_values(instructions, options)


@pytest.mark.parametrize("overlap", [False, True])
def test_single_anchor_bank_replays(overlap):
    """The D3 -> D5 anchor goes through two shared 8-word banks (scalar stores right after
    each record load, one vload) instead of the ALU transpose; with the R4 overlap the
    stores are field readers ordered before the next overlapping load."""
    options = _chain_options(False)
    options["packet_records"][0] = options["packet_records"][0] | {"anchor_bank_count": 2, "fields": [2, 0, 1]}
    if overlap:
        options["packet_strided_selects"] = [[4, g, 2] for g in range(BATCH // 8)]
    instructions, stats = build_tick_tock_kernel_ssa(**(args_to_build_kwargs(**options) | {"verbose": False}))
    assert not stats["budget_exceeded"]
    _replay_values(instructions, options)


@pytest.mark.parametrize("contract", ["graded", "frame-preserving"])
def test_extra_resident_chain_replays_on_any_contract(contract):
    """Chain H3: the depth-5 records (continuing two levels down) live in the extra room, so
    no tree word is written and the frame-preserving contract accepts the build."""
    options = _chain_options(False) | {"memory_contract": contract}
    deep = options["packet_records"][1]
    deep.pop("tree_resident")
    options["packet_records"][1] = deep | {"extra_resident": 0}
    instructions, stats = build_tick_tock_kernel_ssa(**(args_to_build_kwargs(**options) | {"verbose": False}))
    assert not stats["budget_exceeded"]
    _replay_values(instructions, options)
