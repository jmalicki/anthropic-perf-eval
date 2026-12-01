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
    # Without cached selects, rounds 0-2 gather from the words the table overwrites.
    options = _options(DEPTH, BATCH) | {"memory_contract": "graded", "packet_records": _records()}
    with pytest.raises(ValueError, match="still gathers from"):
        build_tick_tock_kernel_ssa(**args_to_build_kwargs(**options))


def test_refuses_a_later_setup_reading_the_overwritten_band():
    shallow, deep = _records()
    options = _graded_options() | {"packet_records": [deep, shallow]}
    with pytest.raises(ValueError, match="list the tree-resident record after it"):
        build_tick_tock_kernel_ssa(**args_to_build_kwargs(**options))
