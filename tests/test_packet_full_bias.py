"""The full-bias address choice preserves every two-bit packet coordinate."""

from itertools import product
from typing import Any

import pytest
import z3

from kernel_build_args import args_to_build_kwargs


def test_two_bit_packet_bias_reassociation_mod_u32():
    scaled_parent, base, stride = z3.BitVecs("scaled_parent base stride", 32)
    for high, low in product((0, 1), repeat=2):
        native = scaled_parent + (base - 2 * stride if high else base) - stride * low
        biases = (base, base - stride, base - 2 * stride, base - 3 * stride)
        full = scaled_parent + biases[2 * high + low]
        proof = z3.Solver()
        proof.add(z3.simplify(native != full))
        assert proof.check() == z3.unsat


def test_full_bias_pairs_normalize_and_reject_duplicates():
    options = args_to_build_kwargs(packet_address_full_bias_sites=[[5, 19], [5, 2]])
    assert options["packet_address_full_bias_sites"] == [(5, 2), (5, 19)]
    with pytest.raises(ValueError, match="distinct"):
        args_to_build_kwargs(packet_address_full_bias_sites=[[5, 2], (5, 2)])


@pytest.mark.parametrize("header", [None, 7, 8])
def test_full_bias_at_raw_pointer_start_on_selected_layouts(header):
    import problem
    from scheduler_rs import build_tick_tock_kernel_ssa
    from upstream.tests import frozen_problem

    height, batch, rounds = 6, 64, 7
    model: Any = problem if header == 8 else frozen_problem
    prefix = [0, 0, 0, 0, 0, 8, 0]
    options: dict[str, Any] = dict(
        forest_height=height,
        batch_size=batch,
        rounds=rounds,
        use_greedy=True,
        tree_reduce_max_depth=2,
        values_only=True,
        index_form="mirrored",
        packet_records=[{"depth": 3, "offset": 0, "fields": [2, 0, 1]}],
        packet_address_reuse_prefix=prefix,
        packet_address_full_bias_sites=[[5, 0]],
        deep_pointer_prefix=prefix,
        deep_pointer_mode="window" if header else "window-flow",
    )
    if header:
        with pytest.raises(ValueError, match="matching fixed header"):
            build_tick_tock_kernel_ssa(
                **args_to_build_kwargs(**options, use_git_sha=False), _deep_pointer_research_header=header
            )
        layout = "frozen7" if header == 7 else "local8"
        options["memory_contract"] = f"frame-preserving,layouts={layout}"
    code, stats = build_tick_tock_kernel_ssa(
        **args_to_build_kwargs(**options, use_git_sha=False), _deep_pointer_research_header=header
    )
    assert not stats["budget_exceeded"]
    assert stats["deep_pointer_selected"][5] == batch // 8

    tree = model.Tree(height, [i**3 + 73 * i for i in range((1 << (height + 1)) - 1)])
    inputs = model.Input([0] * batch, [i**3 + 17 * i for i in range(batch)], rounds)
    entry = model.build_mem_image(tree, inputs)
    expected = list(model.reference_kernel2(entry.copy()))[-1]
    machine = model.Machine(entry.copy(), code, model.DebugInfo({}), n_cores=1)
    machine.enable_pause = machine.enable_debug = False
    machine.run()
    index, values = entry[5:7]
    assert machine.mem[:index] == entry[:index]
    assert machine.mem[values : values + batch] == expected[values : values + batch]
    assert machine.mem[values + batch :] == entry[values + batch :]
