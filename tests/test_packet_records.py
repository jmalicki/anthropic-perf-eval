import json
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
def test_native_layout_and_lookup_choices(depth, batch):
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
    assert len(recipes) == 4
    for cover in selected["covers"]:
        validate_cover(problem, cover)
        assert recipe_for(cover, recipes) in recipes.values()
    for recipe in recipes.values():
        kwargs = args_to_build_kwargs(**(options | recipe))
        instructions, stats = build_tick_tock_kernel_ssa(**(kwargs | {"verbose": False}))
        assert not stats["budget_exceeded"]
        _replay(instructions, options)
    with pytest.raises(ValueError, match="missing required typed port"):
        validate_cover(problem, ("anchored/anchor",))


def test_native_lookup_rejects_missing_anchor():
    _, (first, second) = next(plans(3))
    kwargs = args_to_build_kwargs(**_options(3, 136),
                                  packet_records=[first, second | {"lookup": "anchor"}])
    with pytest.raises(ValueError, match="no incoming anchor"):
        build_tick_tock_kernel_ssa(**kwargs)


def test_record_lease_covers_batch_256_and_restores_output():
    plan_path = Path(__file__).resolve().parents[1] / "docs/studies/stage1-shared-setup-address-897-plan.json"
    plan = json.loads(plan_path.read_text())
    scheduler = {name: value for name, value in plan["build_options"].items()
                 if name.startswith(("greedy", "pressure"))}
    options = _options(5, 256) | scheduler | {
        "forest_height": 10,
        "rounds": 16,
        "greedy_groups_in_flight": 16,
        "merge_hash_stages": True,
        "reassociate_gather_xor": True,
        "index_early_terms": "final",
        "select_bit_source": "path",
        "emission_plan": {"access": plan["access"]},
    }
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


def test_discovery_preserves_explicit_graph_specific_address_forms():
    # Record materialization creates a new SSA graph. Fixed IDs from an
    # incumbent can never be assumed to name that graph's address sites.
    options = _options(5, 256) | {"forest_height": 10, "rounds": 16,
                                  "address_forms": {2217: "a"}}
    assert propose(options, depth_filter=5) == {}
