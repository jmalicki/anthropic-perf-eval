import pytest

from kernel_build_args import args_to_build_kwargs
from scheduler_rs import build_tick_tock_kernel_ssa
from scripts.research.pointer_packet_routes import base_options, recipes
from tests.test_packet_records import _options, _replay


@pytest.mark.parametrize("bank", [False, True])
def test_four_pointers_reach_every_target_and_continue_from_shifted_reads(bank):
    depth, batch, rounds = 3, 88, 9
    source, target = dict(recipes(depth, batch))["direct"]
    # Both the pointer in the source and the outgoing physical-address
    # recurrence must use the actual start of the eight-word target read.
    target["lookbehind"] = True
    groups = batch // 8
    options = _options(depth, batch) | {
        "forest_height": 8, "rounds": rounds,
        "packet_records": [source, target],
        "deep_pointer_mode": "window-flow",
        "deep_pointer_prefix": [groups if r == 7 else 0 for r in range(rounds)],
        "packet_address_reuse_prefix": [groups if r == 7 else 0 for r in range(rounds)],
        "transform": ["packet-grandchild-bank"] if bank else [],
        "packet_grandchild_bank_limit": 1 if bank else None,
    }
    instructions, stats = build_tick_tock_kernel_ssa(
        **(args_to_build_kwargs(**options) | {"verbose": False})
    )
    assert not stats["budget_exceeded"]
    _replay(instructions, options, path_depth=5)


def test_rejects_four_pointer_fields_that_overlap_a_node_field():
    source, target = dict(recipes(3, 88))["direct"]
    source["anchor"]["field"] = 2
    kwargs = args_to_build_kwargs(**_options(3, 88), packet_records=[source, target])
    with pytest.raises(ValueError, match="fields must cover the record exactly"):
        build_tick_tock_kernel_ssa(**kwargs)


def test_full_four_pointer_pair_needs_a_larger_lease_at_depth_five():
    assert set(dict(recipes(5, 256))) == {"packed", "single"}
    assert set(dict(recipes(5, 320))) == {"packed", "single", "direct", "one-bank", "bank"}


@pytest.mark.parametrize(("depth", "batch", "rounds"), [(6, 640, 16), (5, 320, 10)])
def test_rejects_a_single_raw_visit_after_the_second_packet(depth, batch, rounds):
    with pytest.raises(ValueError, match="two raw visits"):
        base_options(depth, batch, rounds)
