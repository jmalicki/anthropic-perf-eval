"""Check the full packet lowering on the unmodified upstream machine."""
import json
import os
import random

import pytest

import problem as dev_isa
from kernel_build_args import build_kernel_with_args
from upstream.tests import frozen_problem as isa


def edge_covering_input(tree, batch, rounds):
    """Choose inputs that exercise all 64 child edges of the depth-5 band."""
    rng = random.Random(937)
    representatives = {}
    for _ in range(10_000):
        initial = rng.getrandbits(32)
        idx, value = 0, initial
        for _ in range(6):
            value = isa.myhash(value ^ tree.values[idx])
            idx = 2 * idx + 1 + (value & 1)
        representatives.setdefault(idx, initial)
        if len(representatives) == 64:
            break
    assert set(representatives) == set(range(63, 127))
    # Both branches of the first and last packets are in the very first SIMD group.
    # The last packet vload starts at index offset 93 and reads through word 100.
    edge_order = [0, 1, 62, 63, *range(2, 62)]
    values = [representatives[63 + edge_order[i % 64]] for i in range(batch)]
    return isa.Input([0] * batch, values, rounds)


@pytest.mark.parametrize(("packet_groups", "rounds", "index_form"), [
    (0, 7, "mirrored"), (1, 14, "zero-based"), (13, 7, "mirrored"),
])
def test_packet_band_restores_indices_and_matches_frozen_reference(packet_groups, rounds, index_form):
    # 104 inputs are the smallest vector-aligned index region that holds a
    # complete packet read. Height 7 leaves nonzero final indices after round 6.
    # The mixed run revisits depth 5 in its final round, without a child visit.
    height, batch = 7, 104
    rng = random.Random(819)
    tree = isa.Tree(height, [rng.getrandbits(32) for _ in range(2 ** (height + 1) - 1)])
    inp = edge_covering_input(tree, batch, rounds)
    mem = isa.build_mem_image(tree, inp)
    instrs, stats = build_kernel_with_args(
        forest_height=height, batch_size=batch, rounds=rounds, use_greedy=True,
        merge_hash_stages=True, index_form=index_form, select_bit_source="path",
        packet_groups=packet_groups, values_only=False, output_json=os.devnull, use_git_sha=False, verbose=False,
    )
    assert not stats["budget_exceeded"]
    program = json.loads(json.dumps(list(instrs)))
    stores = sum(len(bundle.get("store", [])) for bundle in program)
    assert stores == 2 * (batch // isa.VLEN) + (12 if packet_groups else 0)

    machine = isa.Machine(mem, program, isa.DebugInfo({}))
    machine.enable_pause = machine.enable_debug = False
    machine.run()
    expected = list(isa.reference_kernel2(mem.copy(), {}))[-1]
    assert machine.mem == expected


@pytest.mark.parametrize(("packet_groups", "index_form", "output"), [
    (1, "zero-based", {"values_only": True}),
    (13, "mirrored", {"values_only": True}),
    (1, "zero-based", {"values_only": False, "transform": ["values-only"]}),
])
def test_values_only_packets_keep_temporary_indices_and_store_final_values(packet_groups, index_form, output):
    height, batch, rounds = 7, 104, 7
    instrs, stats = build_kernel_with_args(
        forest_height=height, batch_size=batch, rounds=rounds, use_greedy=True,
        **output, index_form=index_form, packet_groups=packet_groups,
        output_json=os.devnull, use_git_sha=False, verbose=False,
    )
    assert not stats["budget_exceeded"]
    program = json.loads(json.dumps(list(instrs)))
    # Twelve packet setup vstores and one final output vstore per SIMD group.
    stores = [op[0] for bundle in program for op in bundle.get("store", [])]
    assert stores == ["vstore"] * (12 + batch // isa.VLEN)
    for seed in (153, 811):
        rng = random.Random(seed)
        tree = isa.Tree(height, [rng.getrandbits(32) for _ in range(2 ** (height + 1) - 1)])
        inp = edge_covering_input(tree, batch, rounds)
        packed = [tree.values[index] ^ 0xB55A4F09
                  for parent in range(31, 63) for index in (parent, 2 * parent + 1, 2 * parent + 2)]
        for simulator in (isa, dev_isa):
            mem = simulator.build_mem_image(tree, inp)
            index_base, value_base = mem[5:7]
            machine = simulator.Machine(mem, program, simulator.DebugInfo({}))
            machine.enable_pause = machine.enable_debug = False
            machine.run()
            expected = list(simulator.reference_kernel2(mem.copy(), {}))[-1]
            # This output contract leaves the packed table in the index buffer.
            expected[index_base:value_base] = packed + mem[index_base + len(packed):value_base]
            assert machine.mem == expected
