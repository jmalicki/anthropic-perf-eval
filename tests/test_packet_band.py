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


@pytest.mark.parametrize(
    ("packet_groups", "rounds", "index_form"),
    [
        (0, 7, "mirrored"),
        (1, 14, "zero-based"),
        (13, 7, "mirrored"),
    ],
)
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
        forest_height=height,
        batch_size=batch,
        rounds=rounds,
        use_greedy=True,
        merge_hash_stages=True,
        index_form=index_form,
        select_bit_source="path",
        packet_groups=packet_groups,
        values_only=False,
        output_json=os.devnull,
        use_git_sha=False,
        verbose=False,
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


@pytest.mark.parametrize(
    ("packet_groups", "index_form", "output"),
    [
        (1, "zero-based", {"values_only": True}),
        (13, "mirrored", {"values_only": True}),
        (1, "zero-based", {"values_only": False, "transform": ["values-only"]}),
    ],
)
def test_values_only_packets_keep_temporary_indices_and_store_final_values(packet_groups, index_form, output):
    height, batch, rounds = 7, 104, 7
    instrs, stats = build_kernel_with_args(
        forest_height=height,
        batch_size=batch,
        rounds=rounds,
        use_greedy=True,
        **output,
        index_form=index_form,
        packet_groups=packet_groups,
        output_json=os.devnull,
        use_git_sha=False,
        verbose=False,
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
        packed = [
            tree.values[index] ^ 0xB55A4F09
            for parent in range(31, 63)
            for index in (parent, 2 * parent + 1, 2 * parent + 2)
        ]
        for simulator in (isa, dev_isa):
            mem = simulator.build_mem_image(tree, inp)
            index_base, value_base = mem[5:7]
            machine = simulator.Machine(mem, program, simulator.DebugInfo({}))
            machine.enable_pause = machine.enable_debug = False
            machine.run()
            expected = list(simulator.reference_kernel2(mem.copy(), {}))[-1]
            # This output contract leaves the packed table in the index buffer.
            expected[index_base:value_base] = packed + mem[index_base + len(packed) : value_base]
            assert machine.mem == expected


@pytest.mark.parametrize(
    ("rounds", "coverage", "index_form"),
    [
        (5, [4], "zero-based"),
        (9, [2], "mirrored"),  # Second visit stops at its parent.
        (10, [0, 3], "zero-based"),
        (10, [4, 1], "mirrored"),
    ],
)
def test_shallow_packet_reuses_one_table_and_restores_indices(rounds, coverage, index_form):
    height, batch = 4, 32
    plan = {"access": ["bits-flow"] * rounds, "shallow_packet_groups": coverage}
    instrs, stats = build_kernel_with_args(
        forest_height=height,
        batch_size=batch,
        rounds=rounds,
        emission_plan=plan,
        use_greedy=True,
        values_only=False,
        index_form=index_form,
        output_json=os.devnull,
        use_git_sha=False,
        verbose=False,
    )
    assert not stats["budget_exceeded"]
    program = json.loads(json.dumps(list(instrs)))
    stores = [op[0] for bundle in program for op in bundle.get("store", [])]
    assert stores == ["vstore"] * (3 + 2 * (batch // isa.VLEN))

    rng = random.Random(811)
    tree = isa.Tree(height, [rng.getrandbits(32) for _ in range(31)])
    inp = isa.Input([0] * batch, [rng.getrandbits(32) for _ in range(batch)], rounds)
    mem = isa.build_mem_image(tree, inp)
    machine = isa.Machine(mem, program, isa.DebugInfo({}))
    machine.enable_pause = machine.enable_debug = False
    machine.run()
    assert machine.mem == list(isa.reference_kernel2(mem.copy(), {}))[-1]


def test_explicit_empty_shallow_coverage_replays_original_kernel():
    def build(plan, **overrides):
        instrs, _ = build_kernel_with_args(
            forest_height=4,
            batch_size=32,
            rounds=5,
            emission_plan=plan,
            use_greedy=True,
            output_json=os.devnull,
            use_git_sha=False,
            verbose=False,
            **overrides,
        )
        return list(instrs)

    row_plan = {"access": ["bits-flow"] * 5}
    with_packet = dict(row_plan, shallow_packet_groups=[4])
    original = build(row_plan)
    assert build(with_packet) != original
    assert build(with_packet, shallow_packet_groups=[]) == original
    assert build(with_packet, shallow_packet_groups=[0]) == original


@pytest.mark.parametrize(
    ("coverage", "rounds", "batch", "deep", "message"),
    [
        ([1], 10, 32, 0, "2 counts"),
        ([1], 5, 24, 0, "32 index words"),
        ([5], 5, 32, 0, "within the batch"),
        ([1], 7, 128, 1, "136 index words"),
    ],
)
def test_shallow_packet_rejects_invalid_coverage_and_extent(coverage, rounds, batch, deep, message):
    with pytest.raises(ValueError, match=message):
        build_kernel_with_args(
            forest_height=7 if deep else 4,
            batch_size=batch,
            rounds=rounds,
            use_greedy=True,
            shallow_packet_groups=coverage,
            packet_groups=deep,
            output_json=os.devnull,
            use_git_sha=False,
            verbose=False,
        )


@pytest.mark.parametrize(
    ("layout", "batch", "groups", "third", "rounds", "index_form", "shallow"),
    [
        ("packed", 232, 1, None, 14, "zero-based", []),  # Last visit stops at depth 5.
        ("packed", 232, 1, None, 15, "zero-based", []),  # Last visit stops at depth 6.
        ("aligned", 256, 3, None, 8, "mirrored", []),
        ("aligned", 288, 3, 1, 8, "zero-based", [2]),
        ("packed", 256, 3, 1, 16, "mirrored", [2, 1]),
    ],
)
def test_three_level_packet_covers_both_branches_and_wraps(layout, batch, groups, third, rounds, index_form, shallow):
    height = 7
    rng = random.Random(683)
    tree = isa.Tree(height, [rng.getrandbits(32) for _ in range(255)])
    representatives = {}
    for _ in range(5_000):
        initial = rng.getrandbits(32)
        idx, val = 0, initial
        for _ in range(7):
            val = isa.myhash(val ^ tree.values[idx])
            idx = 2 * idx + 1 + (val & 1)
        representatives.setdefault(idx, initial)
    # All four leaf paths of the first and last records in one vector.
    values = [representatives[idx] for idx in (*range(127, 131), *range(251, 255))]
    inp = isa.Input([0] * batch, (values * (batch // isa.VLEN)), rounds)
    mem = isa.build_mem_image(tree, inp)
    instrs, stats = build_kernel_with_args(
        forest_height=height,
        batch_size=batch,
        rounds=rounds,
        use_greedy=True,
        merge_hash_stages=True,
        index_form=index_form,
        select_bit_source="path",
        packet_groups=groups,
        packet_levels=3,
        packet_third_level_groups=third,
        packet_layout=layout,
        shallow_packet_groups=shallow,
        values_only=False,
        output_json=os.devnull,
        use_git_sha=False,
        verbose=False,
    )
    assert not stats["budget_exceeded"]
    program = json.loads(json.dumps(list(instrs)))
    machine = isa.Machine(mem, program, isa.DebugInfo({}))
    machine.enable_pause = machine.enable_debug = False
    machine.run()
    assert machine.mem == list(isa.reference_kernel2(mem.copy(), {}))[-1]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"forest_height": 6, "n_nodes": 127}, "complete depth-5 to 7 band"),
        ({"n_nodes": 254}, "complete depth-5 to 7 band"),
        ({"rounds": 7}, "complete depth-5 to 7 band"),
        ({"packet_third_level_groups": 33}, "packet_third_level_groups"),
        ({"batch_size": 224}, "at least 232 index words"),
        ({"batch_size": 232, "packet_layout": "aligned"}, "at least 256 index words"),
        ({"packet_layout": "aligned", "shallow_packet_groups": [1]}, "288 index words"),
    ],
)
def test_unsupported_three_level_footprint_fails_closed(overrides, message):
    import scheduler_rs

    options = dict(forest_height=7, n_nodes=255, batch_size=256, rounds=8, packet_groups=1, packet_levels=3)
    with pytest.raises(ValueError, match=message):
        scheduler_rs.build_tick_tock_kernel_ssa(**(options | overrides))


@pytest.mark.parametrize("deep_groups", [0, 1])
def test_third_level_cap_follows_deep_packet_prefix_override(deep_groups):
    plan = {
        "access": ["bits-flow"] * 5 + ["gather"] * 3,
        "packet_groups": 3,
        "packet_levels": 3,
        "packet_third_level_groups": 3,
    }

    def build(**overrides):
        instrs, _ = build_kernel_with_args(
            forest_height=7,
            batch_size=232,
            rounds=8,
            use_greedy=True,
            emission_plan=plan,
            packet_groups=deep_groups,
            output_json=os.devnull,
            use_git_sha=False,
            verbose=False,
            **overrides,
        )
        return list(instrs)

    # Stage-one probes change only the deep prefix, including its zero-group baseline.
    assert build() == build(packet_third_level_groups=deep_groups)


def test_reuse_actual_packet_address_with_both_headers_and_after_wrap(tmp_path):
    height, batch, rounds = 7, 136, 15
    prefix = [0] * rounds
    prefix[5], prefix[13] = 2, 1
    options = dict(
        forest_height=height,
        batch_size=batch,
        rounds=rounds,
        use_greedy=True,
        merge_hash_stages=True,
        index_form="mirrored",
        select_bit_source="path",
        packet_groups=3,
        shallow_packet_groups=[2, 1],
        values_only=False,
        use_git_sha=False,
        verbose=False,
    )
    programs = []
    for name, reuse in (("control", None), ("reuse", prefix)):
        path = tmp_path / f"{name}.json"
        instrs, stats = build_kernel_with_args(
            **options,
            packet_address_reuse_prefix=reuse,
            output_json=str(path),
        )
        assert not stats["budget_exceeded"]
        programs.append(json.loads(json.dumps(list(instrs))))
    assert programs[0] != programs[1]

    rng = random.Random(819)
    tree = isa.Tree(height, [rng.getrandbits(32) for _ in range(2 ** (height + 1) - 1)])
    inp = edge_covering_input(tree, batch, rounds)
    for simulator in (isa, dev_isa):
        mem = simulator.build_mem_image(tree, inp)
        expected = list(simulator.reference_kernel2(mem.copy(), {}))[-1]
        for program in programs:
            machine = simulator.Machine(mem, program, simulator.DebugInfo({}))
            machine.enable_pause = machine.enable_debug = False
            machine.run()
            assert machine.mem == expected


def test_packet_address_reuse_rejects_prefix_outside_existing_loads():
    prefix = [0] * 7
    prefix[5] = 3
    with pytest.raises((ValueError, RuntimeError), match="packet_address_reuse_prefix"):
        build_kernel_with_args(
            forest_height=7,
            batch_size=136,
            rounds=7,
            use_greedy=True,
            index_form="mirrored",
            packet_groups=3,
            shallow_packet_groups=[2],
            packet_address_reuse_prefix=prefix,
            output_json=os.devnull,
            use_git_sha=False,
            verbose=False,
        )


@pytest.mark.parametrize("flow_bias", [False, True])
def test_reuse_connects_unequal_packet_strides_and_deep_pointer_entry(tmp_path, flow_bias):
    height, batch, rounds = 9, 256, 10
    prefix = [0] * rounds
    prefix[5] = prefix[8] = 4
    pointer_prefix = [0] * rounds
    pointer_prefix[8] = 4
    options = dict(
        forest_height=height,
        batch_size=batch,
        rounds=rounds,
        use_greedy=True,
        merge_hash_stages=True,
        index_form="mirrored",
        select_bit_source="path",
        packet_groups=4,
        packet_levels=3,
        shallow_packet_groups=[4],
        values_only=True,
        deep_pointer_mode="window-flow",
        deep_pointer_prefix=pointer_prefix,
        packet_address_flow_bias=flow_bias,
        transform=["coalesce-loads"],
        use_git_sha=False,
        verbose=False,
    )
    path = tmp_path / "reuse.json"
    instrs, stats = build_kernel_with_args(
        **options,
        packet_address_reuse_prefix=prefix,
        output_json=str(path),
    )
    assert not stats["budget_exceeded"]
    assert ("packet-address-reuse", 8) in stats["transform_sites"]
    program = json.loads(json.dumps(list(instrs)))

    rng = random.Random(702)
    tree = isa.Tree(height, [rng.getrandbits(32) for _ in range(2 ** (height + 1) - 1)])
    inp = edge_covering_input(tree, batch, rounds)
    for simulator in (isa, dev_isa):
        mem = simulator.build_mem_image(tree, inp)
        index_base, value_base = mem[5:7]
        expected = list(simulator.reference_kernel2(mem.copy(), {}))[-1]
        machine = simulator.Machine(mem, program, simulator.DebugInfo({}))
        machine.enable_pause = machine.enable_debug = False
        machine.run()
        assert machine.mem[:index_base] == expected[:index_base]
        assert machine.mem[value_base:] == expected[value_base:]


def test_packet_address_flow_bias_requires_a_tree_entry():
    with pytest.raises((ValueError, RuntimeError), match="packet_address_flow_bias"):
        build_kernel_with_args(
            forest_height=7,
            batch_size=136,
            rounds=7,
            use_greedy=True,
            index_form="mirrored",
            packet_address_flow_bias=True,
            output_json=os.devnull,
            use_git_sha=False,
            verbose=False,
        )


@pytest.mark.parametrize("parity", [0, 1, 2])
def test_strided_select_binds_a_native_child_first_packet(tmp_path, parity):
    import scheduler_rs

    from kernel_build_args import args_to_build_kwargs
    from solver.count_bounds.replay import simulate_samples
    from verification.kernel_dataflow import check

    h, b, r = 6, 32, 7
    shape = dict(forest_height=h, batch_size=b, rounds=r, values_only=False)
    kwargs = args_to_build_kwargs(
        **shape,
        use_greedy=True,
        execution_contract="graded",
        merge_hash_stages=True,
        packet_layout="child-first",
        shallow_packet_groups=[4],
        index_form="mirrored",
        emission_plan={"access": ["bits-flow"] * 4 + ["gather"] * 3},
        packet_strided_select=[4, 0, parity],
        greedy_justify=5,
        use_git_sha=False,
    )
    graph_path = tmp_path / "unplaced.json"
    scheduler_rs.build_tick_tock_kernel_ssa(
        **(kwargs | dict(output_json=str(graph_path), emit_only=True, verbose=False))
    )
    graph = json.loads(graph_path.read_text())
    ssa = graph["ssa_ops"]
    definitions = {op["dest"]: op for op in ssa if op["dest"]}
    selected = [op for op in ssa if op["opcode"] == "demanded_packet_select"]
    assert [op["srcs"][-1]["Imm"] for op in selected] == ([0, 1] if parity == 2 else [parity])
    loads_by_select = {}
    scratch_wars = []
    for select in selected:
        assert select["cycle"] == -1
        assert (select["region"]["round"], select["region"]["group"]) == (4, 0)
        pred, *packets = [definitions[f"v{arg['VReg']['id']}_v"] for arg in select["srcs"][:-1]]
        assert pred["opcode"] == "&" and pred["id"] in select["dep_ids"]
        assert all(p["opcode"] == "vload" and p["id"] in select["dep_ids"] for p in packets)
        loads_by_select[select["id"]] = [p["id"] for p in packets]
        for previous, overwriter in zip(packets, packets[1:]):
            assert {"source": previous["id"], "kind": "waw", "latency": 1} in overwriter["mem_deps"]
            previous_id = previous["dest"].removeprefix("v").removesuffix("_v")
            parent = graph["vector_group_lanes"][previous_id][2]
            reader = next(op for op in ssa if any(arg.get("VReg", {}).get("id") == parent for arg in op["srcs"]))
            assert {"source": reader["id"], "kind": "war", "latency": 0} in overwriter["mem_deps"]
            scratch_wars.append((reader["id"], overwriter["id"]))

    sched_path = tmp_path / "placed.json"
    instrs, stats = scheduler_rs.build_tick_tock_kernel_ssa(
        **(kwargs | dict(output_json=str(sched_path), verbose=False))
    )
    assert not stats["budget_exceeded"]
    schedule = json.loads(sched_path.read_text())
    concrete = {op["id"]: op for op in schedule["ops"]}
    war_times = [(concrete[r]["cycle"], concrete[w]["cycle"]) for r, w in scratch_wars]
    assert all(read <= overwrite for read, overwrite in war_times)
    assert any(read == overwrite for read, overwrite in war_times)
    for select in selected:
        issued = concrete[select["id"]]
        opcode, dest, cond, left, right = issued["slot"]
        assert opcode == "vselect"
        dest, cond, left, right = map(int, (dest, cond, left, right))
        packets = [concrete[i] for i in loads_by_select[select["id"]]]
        offset = select["srcs"][-1]["Imm"]
        assert [int(load["slot"][1]) for load in packets] == [left + offset + 2 * i for i in range(4)]
        assert right == left + 1
        assert issued["writes"] == list(range(dest, dest + isa.VLEN))
        assert set(issued["reads"]) == set(range(cond, cond + isa.VLEN)) | set(range(left, right + isa.VLEN))
        assert max(op["cycle"] for op in packets) < issued["cycle"]
        readers = [op for op in schedule["ops"] if issued["id"] in op["dep_ids"]]
        assert len(readers) == 4
        assert all(issued["cycle"] < op["cycle"] for op in readers)
    kernel = dict(instrs=instrs, **shape)
    assert len(simulate_samples(kernel, seeds=(1, 7, 819))["samples"]) == 6
    proof = check(kernel, schedule)
    assert proof.ok, proof.findings[:1]


def test_strided_select_requires_child_first_offsets():
    with pytest.raises(ValueError, match="two-level child-first packet"):
        build_kernel_with_args(
            forest_height=6,
            batch_size=32,
            rounds=7,
            use_greedy=True,
            shallow_packet_groups=[4],
            packet_layout="packed",
            packet_strided_select=[4, 0, 0],
            verbose=False,
        )


def test_terminal_scratch_and_strided_children_require_different_groups():
    import scheduler_rs

    with pytest.raises(ValueError, match="no vector loads for a strided child readout"):
        scheduler_rs.build_tick_tock_kernel_ssa(
            forest_height=6,
            n_nodes=127,
            batch_size=32,
            rounds=12,
            select_bit_source="path",
            shallow_packet_groups=[4, 4],
            packet_layout="child-first",
            _shallow_scratch_groups=[0],
            packet_strided_select=[11, 0, 2],
        )
