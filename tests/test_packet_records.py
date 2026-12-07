import json
import os
from pathlib import Path
import random

import pytest

from kernel_build_args import args_to_build_kwargs
import problem
from scheduler_rs import build_tick_tock_kernel_ssa
from solver.count_bounds.providers import validate_cover
from solver.count_bounds.record_layouts import choose, plans, propose, recipe_for
from upstream.tests import frozen_problem


def _options(depth, batch):
    return {
        "forest_height": depth + 3,
        "batch_size": batch,
        "rounds": depth + 4,
        "use_greedy": True,
        "greedy_priority": "wavefront",
        "index_form": "mirrored",
        "values_only": True,
        "use_git_sha": False,
        "execution_contract": "graded",
    }


def _replay(instructions, options, *, path_depth=None):
    height, batch, rounds = (options[k] for k in ("forest_height", "batch_size", "rounds"))
    depth = height if path_depth is None else path_depth
    for isa in (problem, frozen_problem):
        rng = random.Random(128340)
        tree = isa.Tree(height, [rng.getrandbits(32) for _ in range((1 << (height + 1)) - 1)])
        # Build one valid batch that reaches every leaf, including both
        # footprint extremes and all four affine descendant digits.
        leaf_inputs = {}
        for _ in range(32_768):
            if len(leaf_inputs) == 1 << depth:
                break
            initial = rng.getrandbits(32)
            value = initial
            index = 0
            for _ in range(depth):
                value = isa.myhash(value ^ tree.values[index])
                index = 2 * index + 1 + (value & 1)
            leaf_inputs[index] = initial
        assert len(leaf_inputs) == 1 << depth
        witnesses = list(leaf_inputs.values())
        inputs = [
            [rng.getrandbits(32) for _ in range(batch)],
            [rng.getrandbits(32) for _ in range(batch)],
            (witnesses * ((batch + len(witnesses) - 1) // len(witnesses)))[:batch],
        ]
        for values_in in inputs:
            data = isa.Input([0] * batch, values_in, rounds)
            memory = isa.build_mem_image(tree, data)
            expected = list(isa.reference_kernel2(memory.copy(), {}))[-1]
            machine = isa.Machine(memory, instructions, isa.DebugInfo({}))
            machine.enable_debug = machine.enable_pause = False
            machine.run()
            indices, values = memory[5:7]
            assert machine.mem[:indices] == expected[:indices]
            assert machine.mem[values:] == expected[values:]


@pytest.mark.parametrize(("depth", "batch"), [(3, 136), (4, 264), (5, 520)])
def test_native_layout_and_lookup_choices(depth, batch, tmp_path):
    options = _options(depth, batch)
    if depth == 5:
        options |= {
            "greedy_groups_in_flight": 16,
            "greedy_barriers": "none",
            "greedy_stagger_cycles": 9,
            "greedy_split_shift": True,
            "pressure_inflation_threshold": 0.95,
            "greedy_alu_priority": "native-first",
        }
    problem, recipes = propose(options, depth_filter=depth)[depth]
    selected = choose(problem)
    assert selected["status"] == "OPTIMAL"
    assert selected["ties_complete"]
    assert len(recipes) == 5
    assert "relative/parent-cursor" in recipes
    for cover in selected["covers"]:
        validate_cover(problem, cover)
        assert recipe_for(cover, recipes) in recipes.values()
    for name, recipe in recipes.items():
        path = tmp_path / "schedule.json"
        capture = name == "relative/parent-cursor" and depth == 3
        kwargs = args_to_build_kwargs(**(options | recipe), output_json=str(path) if capture else os.devnull)
        instructions, stats = build_tick_tock_kernel_ssa(**(kwargs | {"verbose": False}))
        assert not stats["budget_exceeded"]
        _replay(instructions, options)
        if capture:
            from scripts.emission_record_choices import verify_lookup_edges
            from solver.count_bounds.replay import ReplayFailure

            actual = json.loads(path.read_text())
            verify_lookup_edges(actual, recipe["packet_records"])
            ops = {op["id"]: op for op in actual["ssa_ops"]}
            for visit in (depth, depth + 2):
                reads = [
                    op
                    for op in ops.values()
                    if op["opcode"] == "vload"
                    and op.get("region", {}).get("depth") == visit
                    and op["region"].get("group") == 0
                ]
                left, right = reads[:2]
                left["srcs"], right["srcs"] = right["srcs"], left["srcs"]
                with pytest.raises(ReplayFailure, match="lost its parent cursor"):
                    verify_lookup_edges(actual, recipe["packet_records"])
                left["srcs"], right["srcs"] = right["srcs"], left["srcs"]
                scalar = left["srcs"][0]["VReg"]
                scalar["width"] = "vector"
                with pytest.raises(ReplayFailure, match="lost its parent cursor"):
                    verify_lookup_edges(actual, recipe["packet_records"])
                scalar["width"] = "scalar"
                lookup = left
            address = ops[lookup["dep_ids"][0]]
            # Keep every dependency ID but redirect the FMA's actual addend.
            address["srcs"][2] = address["srcs"][0]
            with pytest.raises(ReplayFailure, match="lost its parent cursor"):
                verify_lookup_edges(actual, recipe["packet_records"])
    with pytest.raises(ValueError, match="missing required typed port"):
        validate_cover(problem, ("anchored/anchor",))


def test_native_lookup_rejects_missing_anchor():
    _, (first, second) = next(plans(3))
    kwargs = args_to_build_kwargs(**_options(3, 136), packet_records=[first, second | {"lookup": "anchor"}])
    with pytest.raises(ValueError, match="no incoming anchor"):
        build_tick_tock_kernel_ssa(**kwargs)


@pytest.mark.parametrize("share_staging_address", [False, True])
def test_packet_anchor_can_address_its_target_setup_store(share_staging_address, tmp_path):
    options = _options(3, 136)
    first, target = dict(plans(3))["anchored/anchor"]
    first["anchor"]["share_staging_address"] = share_staging_address
    target["lookbehind"] = True
    output = tmp_path / "schedule.json"
    kwargs = args_to_build_kwargs(**options, packet_records=[first, target], output_json=str(output))
    instructions, stats = build_tick_tock_kernel_ssa(**kwargs)
    assert not stats["budget_exceeded"]
    _replay(instructions, options)

    graph = json.loads(output.read_text())
    stores = [op for op in graph["ssa_ops"] if op["opcode"] == "vstore"]
    lanes = graph["vector_group_lanes"]
    setup_payload_words = {
        word
        for op in stores
        if op["source_info"]["phase"] == "load_data"
        for word in lanes.get(str(op["srcs"][1]["VReg"]["id"]), ())
    }
    shared = {op["srcs"][0]["VReg"]["id"] for op in stores} & setup_payload_words
    assert len(shared) == (4 if share_staging_address else 0)


def test_record_lease_covers_batch_256_and_restores_output():
    plan_path = Path(__file__).resolve().parents[1] / "docs/studies/stage1-shared-setup-address-897-plan.json"
    plan = json.loads(plan_path.read_text())
    scheduler = {
        name: value for name, value in plan["build_options"].items() if name.startswith(("greedy", "pressure"))
    }
    options = (
        _options(5, 256)
        | scheduler
        | {
            "forest_height": 10,
            "rounds": 16,
            "greedy_groups_in_flight": 16,
            "merge_hash_stages": True,
            "reassociate_gather_xor": True,
            "index_early_terms": "final",
            "select_bit_source": "path",
            "emission_plan": {"access": plan["access"]},
        }
    )
    _, recipes = propose(options, depth_filter=5)[5]
    recipe = recipes["anchored/anchor"]
    target = recipe["packet_records"][1]
    assert target["offset"] == 128
    assert target["lease_values"] and target["lookbehind"]

    kwargs = args_to_build_kwargs(**(options | recipe))
    instructions, stats = build_tick_tock_kernel_ssa(**(kwargs | {"verbose": False}))
    assert not stats["budget_exceeded"]
    _replay(instructions, options, path_depth=8)

    for invalid in ({"lookbehind": False}, {"offset": 129}, {"lease_values": False}):
        overridden = [recipe["packet_records"][0], target | invalid]
        kwargs = args_to_build_kwargs(**(options | {"packet_records": overridden}))
        with pytest.raises(ValueError, match="escapes its .*word input lease"):
            build_tick_tock_kernel_ssa(**kwargs)


def test_layout_discovery_keeps_legal_packed_candidate():
    options = _options(5, 240) | {"forest_height": 10, "rounds": 16}
    model, recipes = propose(options, depth_filter=5)[5]
    assert set(recipes) == {"native", "packed/mirrored"}
    assert recipes["packed/mirrored"]["packet_records"][1]["lookbehind"]
    assert any(provider.id == "packed/mirrored" for provider in model.providers)


def test_tree_packet_lease_rejects_unsafe_boundaries():
    from scripts.research.tree_packet_lease import options, records

    base = options()
    for parent, offset, msg in (
        (86, 1040, "invalid split tree packet geometry"),
        (88, 1023, "no safe restore before the original tree visit"),
    ):
        build = base | {"packet_records": records(parent, offset, four_pointers=True)}
        with pytest.raises(ValueError, match=msg):
            build_tick_tock_kernel_ssa(**args_to_build_kwargs(**build))

    build = base | {"packet_records": records(88, 1040, four_pointers=True), "rounds": 20, "emission_plan": None}
    with pytest.raises(ValueError, match="no safe restore before the original tree visit"):
        build_tick_tock_kernel_ssa(**args_to_build_kwargs(**build))


def test_discovery_preserves_explicit_graph_specific_address_forms():
    # Record materialization creates a new SSA graph. Fixed IDs from an
    # incumbent can never be assumed to name that graph's address sites.
    options = _options(5, 256) | {"forest_height": 10, "rounds": 16, "address_forms": {2217: "a"}}
    assert propose(options, depth_filter=5) == {}


def test_solver_shared_record_replays_native_both_layouts(tmp_path):
    import multiprocessing

    from solver.count_bounds.record_geometry import Geometry, native_recipe, solve
    from solver.count_bounds.record_layouts import apply_shared_users, shared_user_problem

    options = _options(5, 256) | {
        "forest_height": 10,
        "rounds": 16,
        "greedy_barriers": "none",
        "greedy_groups_in_flight": 16,
        "greedy_alu_priority": "native-first",
        "greedy_split_shift": True,
    }
    geometry = Geometry(width=8, path_bits=2, parent_words=3, descendant_words=3, row_limit=15)
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        report = pool.apply(solve, (geometry,), {"fixed_lanes": False, "objective": "role_lanes"})
    assert report["status"] == "OPTIMAL"

    def make_recipe(users):
        return native_recipe(geometry, report["witness"], depth=5, offset=0, batch_size=256, users=users)

    recipes = {"shared": make_recipe(None), "mixed-shared": make_recipe(range(0, 32, 2))}
    problem, emitted = propose(options, depth_filter=5, verified_layouts={5: recipes})[5]
    assert emitted["shared"] == recipes["shared"]
    assert emitted["mixed-shared"] == recipes["mixed-shared"]
    assert choose(problem)["status"] == "OPTIMAL"
    graph_path = tmp_path / "unplaced.json"

    def graph(recipe):
        kwargs = args_to_build_kwargs(**(options | recipe), output_json=str(graph_path))
        build_tick_tock_kernel_ssa(**(kwargs | {"emit_only": True, "verbose": False}))
        return json.loads(graph_path.read_text())

    groups = shared_user_problem(graph(make_recipe([])), graph(recipes["shared"]))
    selection = choose(groups)
    assert selection["status"] == "OPTIMAL"
    cover = selection["covers"][0]
    validate_cover(groups, cover)
    recipes["selected"] = apply_shared_users(cover, recipes["shared"])
    for recipe in recipes.values():
        kwargs = args_to_build_kwargs(**(options | recipe))
        instructions, stats = build_tick_tock_kernel_ssa(**(kwargs | {"verbose": False}))
        assert not stats["budget_exceeded"]
        _replay(instructions, options, path_depth=8)


def test_forward_four_pointer_packets_compile_a_mixed_d8_cover(tmp_path):
    from scripts.research.tree_packet_lease import carry_witness, geometry_witness, options, records
    from solver.count_bounds.record_layouts import unplaced_schedule
    from solver.count_bounds.strided_packets import materialize, project
    from verification.kernel_dataflow import check

    build = options() | {
        "deep_pointer_mode": "window-flow",
        "deep_pointer_prefix": [32 if r == 9 else 0 for r in range(16)],
        "packet_address_reuse_prefix": [32 if r == 9 else 0 for r in range(16)],
        "greedy_justify": 0,
    }
    recipe = records(40, 1040, four_pointers=True, tree_first=True, forward_d7=True)
    geometry = geometry_witness(recipe)
    assert geometry["d7_tree_read_words"] == [1927, 2047]
    assert geometry["d7_input_read_words"] == [0, 269]

    baseline = unplaced_schedule(build, recipe, tmp_path / "forward.json")
    offered = unplaced_schedule(
        build | {"packet_strided_selects": [[8, 0, 2], [8, 1, 2]]},
        recipe,
        tmp_path / "offer.json",
    )
    problem, lowers = project(baseline, offered, child_round=8)
    cover = tuple(
        site.replace(":keep", ":strided") if site in {"packet:8:0:keep", "packet:8:1:keep"} else site
        for site in problem.baseline
    )
    choices = materialize(problem, lowers, cover)
    assert choices == {"packet_strided_selects": [[8, 0, 2], [8, 1, 2]]}

    path = tmp_path / "placed.json"
    kwargs = args_to_build_kwargs(**(build | choices | {"packet_records": recipe}), output_json=str(path))
    tape, stats = build_tick_tock_kernel_ssa(**(kwargs | {"verbose": False}))
    schedule = json.loads(path.read_text())
    assert not stats["budget_exceeded"]
    assert carry_witness(schedule) == 32
    by_id = {op["id"]: op for op in schedule["ssa_ops"]}
    typed = [op for op in by_id.values() if op["opcode"] == "demanded_packet_select"]
    assert sorted(op["region"]["group"] for op in typed) == [0, 0, 1, 1]
    parent_wars = [
        (by_id[edge["source"]]["cycle"], op["cycle"])
        for op in by_id.values()
        if op["opcode"] == "vload"
        for edge in op.get("mem_deps", ())
        if edge["kind"] == "war" and by_id[edge["source"]]["engine"] == "alu"
    ]
    assert len(parent_wars) == 12
    assert all(parent <= overwrite for parent, overwrite in parent_wars)
    assert any(parent == overwrite for parent, overwrite in parent_wars)
    proof = check(tape, schedule)
    assert proof.ok, proof.findings[:1]


def _signed_record():
    starts = [3, 0, 9, 12]
    fields = [8, 6, 7]
    return dict(
        depth=5,
        offset=24,
        fields=fields,
        lease_values=True,
        shared=dict(
            row_words=15,
            legacy_start=6,
            signed_steps=[-3, 3],
            starts=starts,
            parent_fields=fields,
            descendant_fields=[[s + 2, s, s + 1] for s in starts],
        ),
    )


@pytest.mark.parametrize("defect", ["step", "overflow", "field", "mixed", "end"])
def test_signed_record_rejects_inconsistent_witness(defect):
    record = _signed_record()
    if defect == "step":
        record["shared"]["signed_steps"].reverse()
    elif defect == "overflow":
        record["shared"]["signed_steps"][0] = -(1 << 63)
    elif defect == "field":
        record["shared"]["descendant_fields"][1][2] = 0
    elif defect == "mixed":
        record["shared_users"] = [0]
    else:
        record["offset"] = 32  # last VLOAD would read through word 516
    kwargs = args_to_build_kwargs(**_options(5, 256), packet_records=[record])
    with pytest.raises(ValueError, match="invalid shared record geometry|escapes its .*input lease"):
        build_tick_tock_kernel_ssa(**kwargs)


def test_signed_record_reads_tail_fields_in_reverse_load_order(tmp_path):
    from verification.kernel_dataflow import check

    starts = [4, 0, 12, 16]
    fields = [13, 8, 9]
    record = {
        "depth": 3,
        "offset": 0,
        "fields": fields,
        "lease_values": True,
        "shared": {
            "row_words": 24,
            "legacy_start": 8,
            "signed_steps": [-4, 4],
            "starts": starts,
            "parent_fields": fields,
            "descendant_fields": [[s, s + 6, s + 7] for s in starts],
        },
    }
    options = _options(3, 128)
    graph = tmp_path / "schedule.json"
    kwargs = args_to_build_kwargs(
        **options, packet_records=[record], packet_strided_selects=[[6, 0, 2], [6, 1, 1]], output_json=str(graph)
    )
    tape, stats = build_tick_tock_kernel_ssa(**kwargs)
    assert not stats["budget_exceeded"]
    schedule = json.loads(graph.read_text())
    selects = [op for op in schedule["ssa_ops"] if op["opcode"] == "demanded_packet_select"]
    assert sorted(op["srcs"][-1]["Imm"] for op in selects) == [2, 3, 3]
    proof = check(tape, schedule)
    assert proof.ok, proof.findings[:1]
    _replay(tape, options)


@pytest.mark.parametrize("change", ["even", "reordered", "ambiguous"])
def test_joint_digit_rejects_inconsistent_address(change):
    record = _signed_record()
    shared = record["shared"]
    shared.pop("signed_steps")
    shared["joint_digit_stride"] = 3
    shared["starts"] = [9, 6, 3, 0]
    shared["legacy_start"] = 12
    shared["parent_fields"] = record["fields"] = [14, 12, 13]
    shared["descendant_fields"] = [[start + 2, start, start + 1] for start in shared["starts"]]
    if change == "even":
        shared["joint_digit_stride"] = 4
    elif change == "reordered":
        shared["starts"].reverse()
    else:
        shared["signed_steps"] = [-3, 3]
    kwargs = args_to_build_kwargs(**_options(5, 256), packet_records=[record])
    with pytest.raises(ValueError, match="invalid shared record geometry"):
        build_tick_tock_kernel_ssa(**kwargs)


@pytest.mark.parametrize("displacement", [0, 3])
def test_joint_digit_feeds_four_level_tree_pointer(displacement, tmp_path):
    from verification.kernel_dataflow import check

    # Zero displacement can keep the ordinary digit. This row uses a separate
    # parent role permutation from the three descendant fields in the same window.
    if displacement == 0:
        starts, window, parent, roles = [9, 6, 3, 0], 0, [2, 0, 1], [5, 3, 4]
    else:
        starts, window, parent, roles = [12, 9, 6, 3], 0, [2, 0, 1], [2, 0, 1]
    shared = dict(
        row_words=15,
        legacy_start=window,
        joint_digit_stride=3,
        starts=starts,
        parent_fields=parent,
        descendant_fields=[[start + rel for rel in roles] for start in starts],
    )
    options = _options(3, 128) | dict(
        forest_height=8,
        rounds=9,
        deep_pointer_mode="window-flow",
        deep_pointer_prefix=[0] * 7 + [16, 0],
        packet_address_reuse_prefix=[0] * 7 + [16, 0],
        packet_address_full_bias_sites=[[7, 1], [7, 7]],
        packet_records=[dict(depth=3, offset=0, fields=parent, shared=shared, lease_values=True)],
    )
    if displacement == 0:
        for full_bias in ([], options["packet_address_full_bias_sites"]):
            capped = options | dict(
                packet_levels=3, packet_third_level_groups=1, packet_address_full_bias_sites=full_bias
            )
            with pytest.raises(ValueError, match="packet_address_reuse_prefix"):
                build_tick_tock_kernel_ssa(**args_to_build_kwargs(**capped))
    if displacement == 3:
        shared["signed_digit_bias"] = True
        with pytest.raises(ValueError, match="invalid shared record geometry"):
            build_tick_tock_kernel_ssa(**args_to_build_kwargs(**options))
        shared.pop("signed_digit_bias")
    graph = tmp_path / "joint.json"
    tape, stats = build_tick_tock_kernel_ssa(**args_to_build_kwargs(**options, output_json=str(graph)))
    assert not stats["budget_exceeded"]
    proof = check(tape, json.loads(graph.read_text()))
    assert proof.ok, proof.findings[:1]
    _replay(tape, options)


@pytest.mark.parametrize("digit_offset", [-4, -2])
def test_signed_digit_drives_both_packet_and_later_address(digit_offset, tmp_path):
    from verification.kernel_dataflow import check

    if digit_offset == -4:
        pitch, window, stride, starts, parent, roles = 15, 0, -3, [3, 6, 9, 12], [2, 0, 1], [2, 0, 1]
    else:
        pitch, window, stride, starts, parent, roles = 19, 5, -5, [0, 5, 10, 15], [5, 9, 10], [3, 1, 2]
    shared = dict(
        row_words=pitch,
        legacy_start=window,
        joint_digit_stride=stride,
        starts=starts,
        signed_digit_bias=True,
        parent_fields=parent,
        descendant_fields=[[a + r for r in roles] for a in starts],
    )
    record = dict(depth=3, offset=0, fields=parent, shared=shared, lease_values=True)
    options = _options(3, 128) | dict(
        forest_height=8,
        rounds=9,
        deep_pointer_mode="window-flow",
        deep_pointer_prefix=[0] * 7 + [16, 0],
        packet_address_reuse_prefix=[0] * 7 + [16, 0],
        packet_address_full_bias_sites=[[7, 1]],
        packet_records=[record],
    )
    graph = tmp_path / "signed.json"
    tape, stats = build_tick_tock_kernel_ssa(**args_to_build_kwargs(**options, output_json=str(graph)))
    assert not stats["budget_exceeded"]
    proof = check(tape, json.loads(graph.read_bytes()))
    assert proof.ok, proof.findings[:1]
    _replay(tape, options)
    if digit_offset == -4:
        # The same folded digit can feed a compact record four levels later.
        options.update(
            batch_size=256,
            rounds=9,
            greedy_barriers="none",
            greedy_stagger_cycles=9,
            greedy_groups_in_flight=8,
            deep_pointer_mode="off",
            deep_pointer_prefix=None,
            packet_address_reuse_prefix=[0] * 7 + [32, 0],
            packet_records=[record, dict(depth=7, offset=120, fields=[2, 0, 1], lease_values=True)],
        )
        tape, _ = build_tick_tock_kernel_ssa(**args_to_build_kwargs(**options))
        _replay(tape, options)


@pytest.mark.parametrize("reverse_rows", [False, True])
@pytest.mark.parametrize(("polynomial_bits", "oldest_first"), [(0, True), (2, True), (3, True), (2, False), (3, False)])
def test_terminal_scratch_uses_the_selected_standalone_record(tmp_path, polynomial_bits, oldest_first, reverse_rows):
    options = {
        "forest_height": 4,
        "batch_size": 32,
        "rounds": 10,
        "index_form": "mirrored",
        "values_only": True,
        "select_bit_source": "path",
        "use_greedy": True,
        "execution_contract": "graded",
        "packet_records": [{"depth": 3, "offset": 0, "fields": [2, 0, 1], "reverse_rows": reverse_rows}],
    }
    path = tmp_path / "schedule.json"
    kwargs = args_to_build_kwargs(**options, output_json=str(path), use_git_sha=False)
    instructions, _ = build_tick_tock_kernel_ssa(
        **(kwargs | {"verbose": False}),
        _shallow_scratch_groups=[0],
        _shallow_scratch_fma_leaves=0 if polynomial_bits else 2,
        _shallow_scratch_polynomial_bits=polynomial_bits,
        _shallow_scratch_polynomial_early=oldest_first,
    )
    ops = json.loads(path.read_text())["ssa_ops"]
    visits = [
        op["region"]["group"]
        for op in ops
        if op["opcode"] == "vload"
        and op.get("region", {}).get("round") == 8
        and op["region"]["kind"].startswith("tree_access:")
    ]
    assert sorted(visits) == [group for group in (1, 2, 3) for _ in range(8)]
    _replay(instructions, options)


@pytest.mark.parametrize(
    ("reverse_rows", "unit_carry", "anchored"),
    [(False, False, False), (False, True, False), (True, False, False), (True, True, False), (True, True, True)],
)
def test_signed_stride_packet_carry_preserves_full_frame(reverse_rows, unit_carry, anchored, tmp_path):
    """The same real stored row feeds both packet lookup and a one-unit raw gather."""
    import json

    from verification.kernel_dataflow import check, format_report

    groups = 17
    options = _options(3, 8 * groups) | {
        "forest_height": 8,
        "rounds": 9,
        "cached_select": "bits",
        "tree_reduce_max_depth": 2,
        "greedy_barriers": "none",
        "greedy_stagger_cycles": 9,
        "greedy_groups_in_flight": 8,
        "packet_records": [
            {"depth": 3, "offset": 0, "fields": [2, 0, 1]},
            {
                "depth": 5,
                "offset": 24,
                "fields": [2, 0, 1],
                "stride": 4,
                "lease_values": True,
                "reverse_rows": reverse_rows,
                "unit_carry": unit_carry,
            },
        ],
        "packet_address_reuse_prefix": [groups if r in (5, 7) else 0 for r in range(9)],
        "deep_pointer_mode": "window-flow",
        "deep_pointer_prefix": [groups if r >= 7 else 0 for r in range(9)],
        "packet_address_full_bias_sites": [[7, g] for g in range(groups)],
    }
    if anchored:
        options["batch_size"] += 8
        groups += 1
        options["packet_records"][0]["anchor"] = {"field": 3, "target_depth": 5}
        options["packet_records"][1].update(offset=32, lookup="anchor")
        options["packet_address_reuse_prefix"] = [groups if r == 7 else 0 for r in range(9)]
        options["deep_pointer_prefix"] = [groups if r >= 7 else 0 for r in range(9)]
        options["packet_address_full_bias_sites"] = [[7, g] for g in range(groups)]
    output = tmp_path / "schedule.json"
    instructions, stats = build_tick_tock_kernel_ssa(
        **(args_to_build_kwargs(output_json=str(output), **options) | {"verbose": False})
    )
    assert not stats["budget_exceeded"]
    schedule = json.loads(output.read_bytes())
    checked = check(instructions, schedule)
    assert checked.ok, format_report(checked)
    _replay(instructions, options, path_depth=7)
    address_producers = {
        parent
        for op in schedule["ssa_ops"]
        if op["opcode"] == "vload"
        and (op.get("source_info") or {}).get("round") == 7
        and (op.get("source_info") or {}).get("phase") == "tree_access"
        for parent in op["dep_ids"]
    }
    addresses = [op for op in schedule["ssa_ops"] if op["id"] in address_producers]
    chosen = "-" if reverse_rows and unit_carry else "+" if unit_carry else "multiply_add"
    assert len([op for op in addresses if op["opcode"] == chosen]) == groups


def test_leased_packet_scratch_routing_keeps_bank_routes_exclusive(tmp_path):
    options = _options(3, 32)
    record = {"depth": 3, "offset": 16, "fields": [2, 0, 1], "lease_values": True}
    for transform in ("route-lanes-bank-one", "route-lanes-bank-sites"):
        kwargs = args_to_build_kwargs(**options, packet_records=[record], transform=[transform])
        with pytest.raises(ValueError, match="exclusive native memory effects"):
            build_tick_tock_kernel_ssa(**kwargs)
    kwargs = args_to_build_kwargs(
        **options, packet_records=[record], transform=["route-lanes-scratch-one"], route_lane_sites=[]
    )
    kwargs["output_json"] = str(tmp_path / "schedule.json")
    instructions, _ = build_tick_tock_kernel_ssa(**kwargs)
    _replay(instructions, options)
