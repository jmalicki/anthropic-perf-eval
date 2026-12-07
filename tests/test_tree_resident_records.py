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
            assert machine.mem[values : values + batch] == expected[values : values + batch]


def test_tree_resident_records_replay_under_graded():
    options = _graded_options() | {"packet_records": _records()}
    instructions, stats = build_tick_tock_kernel_ssa(**(args_to_build_kwargs(**options) | {"verbose": False}))
    assert not stats["budget_exceeded"]
    _replay_values(instructions, options)


def test_mirrored_lookup_of_a_tree_resident_table_replays(tmp_path):
    """A tree-resident table read by a mirrored (unanchored) lookup: its address must be based on
    the tree pointer, where setup wrote the table (#321 review: it was based on the index
    pointer, reading the indices region under a tree memory label)."""
    import json

    from verification.kernel_dataflow import check, format_report

    shallow, deep = dict(plans(DEPTH))["packed/mirrored"]
    assert deep["lookup"] == "mirrored"
    options = _graded_options() | {"packet_records": [shallow, deep | {"offset": 0, "tree_resident": 0}]}
    out = tmp_path / "sched.json"
    instructions, stats = build_tick_tock_kernel_ssa(
        **(args_to_build_kwargs(output_json=str(out), **options) | {"verbose": False})
    )
    assert not stats["budget_exceeded"]
    report = check(instructions, json.load(open(out)))
    assert report.ok, format_report(report)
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


def _chain_options(deep_pointer, flow=False, lookup="anchor"):
    """Chain part B on a small shape: depth-5 records in the tree at a 4-word stride; the
    depth-7 gather (round 7) takes its address from the depth-5 record address."""
    groups = BATCH // 8
    options = _graded_options() | {"forest_height": 8, "rounds": 10}
    options["packet_records"] = _records(stride=4, continue_pointer=True, continue_pointer_flow=flow, lookup=lookup)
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


@pytest.mark.parametrize("flow", [False, True])
def test_chained_address_from_a_mirrored_lookup_replays(flow, tmp_path):
    """The R39 continuation reads the depth-5 record address of a group that reached it by
    the mirrored (unanchored) lookup: that address must be the tree-based one setup wrote."""
    import json

    from verification.kernel_dataflow import check, format_report

    options = _chain_options(False, flow, lookup="mirrored")
    out = tmp_path / "sched.json"
    instructions, stats = build_tick_tock_kernel_ssa(
        **(args_to_build_kwargs(output_json=str(out), **options) | {"verbose": False})
    )
    assert not stats["budget_exceeded"]
    report = check(instructions, json.load(open(out)))
    assert report.ok, format_report(report)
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


def restored_record_options(anchored, tree_offset):
    d3 = {
        "depth": 3,
        "offset": 0,
        "fields": [2, 0, 1],
        "tree_resident": tree_offset,
        "tree_resident_restore": True,
    }
    d5 = {
        "depth": 5,
        "offset": 384,
        "fields": [0, 2, 3],
        "lease_values": True,
        "lookbehind": True,
        "anchor": {"field": 1, "target_depth": 7},
    }
    d7 = {"depth": 7, "offset": 0, "fields": [2, 0, 1], "lease_values": True}
    if anchored:
        d7["lookup"] = "anchor"
    return _graded_options() | {
        "memory_contract": "frame-preserving",
        "forest_height": 9,
        "batch_size": 256,
        "rounds": 9,
        "packet_records": [d3, d5, d7],
        "packet_address_reuse_prefix": [32 if r == 5 or r == 7 and not anchored else 0 for r in range(9)],
        "packet_strided_selects": [[r, g, 2] for r in (4, 6, 8) for g in range(32)],
    }


def full_restored_record_options(tree_offset, *, late_stage):
    options = restored_record_options(False, tree_offset)
    records = options["packet_records"]
    return options | {
        "forest_height": 10,
        "rounds": 16,
        "packet_records": records[1:] + records[:1] if late_stage else records,
        "packet_address_reuse_prefix": [32 if r in (5, 7) else 0 for r in range(16)],
        "packet_strided_selects": [[r, g, 2] for r in (4, 6, 8, 15) for g in range(32)],
    }


@pytest.mark.parametrize(("late_stage", "starts"), [(False, []), (True, [[36, 488]])])
def test_native_restored_packet_windows_follow_setup_and_raw_readers(late_stage, starts, tmp_path):
    import json

    output = tmp_path / "ssa.json"
    options = full_restored_record_options(7, late_stage=late_stage)
    kwargs = args_to_build_kwargs(**options, output_json=str(output))
    build_tick_tock_kernel_ssa(**(kwargs | {"emit_only": True, "verbose": False}))
    [placement] = json.loads(output.read_bytes())["restored_packet_placement_windows"]
    assert placement["depth"] == 3
    assert placement["source"] == 7
    assert placement["staged_words"] == 24
    assert placement["read_words"] == 29
    assert placement["starts"] == starts


@pytest.mark.parametrize(("start", "reason"), [(35, "original packet window"), (488, "overlaps observer")])
def test_full_native_restored_packet_refuses_just_outside_discovered_window(start, reason, tmp_path):
    options = full_restored_record_options(start, late_stage=True)
    kwargs = args_to_build_kwargs(**options, output_json=str(tmp_path / "ssa.json"))
    with pytest.raises(ValueError, match=reason):
        build_tick_tock_kernel_ssa(**(kwargs | {"emit_only": True, "verbose": False}))


@pytest.mark.parametrize("anchored", [False, True])
@pytest.mark.parametrize("tree_offset", [7, 600])
def test_restored_tree_record_retains_frame_and_real_d7_packet(anchored, tree_offset, tmp_path):
    import json

    from tests.test_packet_records import _replay
    from verification.kernel_dataflow import check, format_report

    options = restored_record_options(anchored, tree_offset)
    out = tmp_path / "sched.json"
    instructions, stats = build_tick_tock_kernel_ssa(
        **(args_to_build_kwargs(output_json=str(out), **options) | {"verbose": False})
    )
    assert not stats["budget_exceeded"]
    report = check(instructions, json.loads(out.read_bytes()))
    assert report.ok, format_report(report)
    _replay(instructions, options, path_depth=8)


@pytest.mark.parametrize("resident_depth", [3, 5])
def test_affine_carry_through_plain_tree_resident_records(resident_depth, tmp_path):
    """Exercise both directions across Tree and Indices, then carry on to a raw window."""
    import json

    from verification.kernel_dataflow import check, format_report

    options = _graded_options() | {"forest_height": 8, "rounds": 9}
    groups = options["batch_size"] // 8
    options["packet_records"] = [
        {"depth": 3, "offset": 0, "fields": [2, 0, 1]},
        {"depth": 5, "offset": 24, "fields": [2, 0, 1]},
    ]
    resident = next(record for record in options["packet_records"] if record["depth"] == resident_depth)
    resident.update(offset=0, tree_resident=0 if resident_depth == 3 else 23)
    if resident_depth == 3:
        resident["stride"] = 4  # Cancel the even stride before taking its modular inverse.
    options["packet_address_reuse_prefix"] = [groups if r in (5, 7) else 0 for r in range(options["rounds"])]
    options["deep_pointer_mode"] = "window-flow"
    options["deep_pointer_prefix"] = [groups if r >= 7 else 0 for r in range(options["rounds"])]
    out = tmp_path / "schedule.json"
    instructions, stats = build_tick_tock_kernel_ssa(
        **(args_to_build_kwargs(output_json=str(out), **options) | {"verbose": False})
    )
    assert not stats["budget_exceeded"]
    checked = check(instructions, json.loads(out.read_bytes()))
    assert checked.ok, format_report(checked)
    _replay_values(instructions, options)

    protected = options | {"memory_contract": "frame-preserving"}
    with pytest.raises(ValueError, match="memory contract does not allow it"):
        build_tick_tock_kernel_ssa(**args_to_build_kwargs(**protected))


def _split_signed_recipe(tree_offset):
    signed = {"pitch": 88, "strides": [9, 6], "tree_offset": tree_offset}
    return [
        {"depth": 3, "offset": 51, "fields": [0, 1, 2], "signed_product": signed},
        {
            "depth": 5,
            "offset": 0,
            "fields": [0, 1, 2],
            "bilinear": {
                "strides": [16, -15],
                "source_offset": 51,
                "source_stride": 3,
                "source_signed_product": signed,
            },
        },
    ]


def _split_signed_options(tree_offset=8):
    return {
        "forest_height": 6,
        "batch_size": 88,
        "rounds": 7,
        "execution_contract": "graded",
        "memory_contract": "frame-preserving,tree=may-overwrite",
        "index_form": "mirrored",
        "values_only": True,
        "merge_hash_stages": True,
        "cached_select": "bits-flow",
        "greedy_priority": "wavefront",
        "greedy_barriers": "none",
        "greedy_groups_in_flight": 8,
        "use_greedy": True,
        "select_bit_source": "path",
        "packet_records": _split_signed_recipe(tree_offset),
    }


def test_split_signed_tiles_replay(tmp_path):
    import json

    from verification.kernel_dataflow import check

    options = _split_signed_options()
    out = tmp_path / "schedule.json"
    tape, stats = build_tick_tock_kernel_ssa(
        **(args_to_build_kwargs(output_json=str(out), **options) | {"verbose": False})
    )
    assert not stats["budget_exceeded"]
    assert check(tape, json.loads(out.read_bytes())).ok
    _replay_values(tape, options)


def test_split_signed_tiles_require_disposable_tree():
    options = _split_signed_options() | {"memory_contract": "frame-preserving"}
    with pytest.raises(ValueError, match="disposable Tree and Indices"):
        build_tick_tock_kernel_ssa(**args_to_build_kwargs(**options))


def test_split_signed_tiles_refuse_late_raw_observer():
    options = _split_signed_options(tree_offset=80) | {"forest_height": 8, "rounds": 9}
    with pytest.raises((RuntimeError, ValueError), match=r"overlaps observer .*round Some\(7\)"):
        build_tick_tock_kernel_ssa(**args_to_build_kwargs(**options))


@pytest.mark.parametrize(
    ("offset", "message"),
    [
        (30, "overlaps the original packet window"),
        (384, "overlaps observer"),
        (1000, "reads past the tree"),
    ],
)
def test_relocated_tree_record_refuses_conflicting_footprints(offset, message, tmp_path):
    options = restored_record_options(False, offset)
    kwargs = args_to_build_kwargs(**options, output_json=str(tmp_path / "ssa.json"))
    with pytest.raises(ValueError, match=message):
        build_tick_tock_kernel_ssa(**(kwargs | {"emit_only": True, "verbose": False}))
