"""Regression checks for explicit non-prefix grandchild-bank materialization."""

import json

import pytest

from kernel_build_args import EMISSION_DEFAULTS, TRANSFORM_RULES, args_to_build_kwargs
from scripts.emission_encoded_gather_choices import unplaced_graph
from scripts.emission_memory_choices import seed_memory_options


def test_nonprefix_grandchild_bank_selection_is_exact(tmp_path):
    options = dict(
        forest_height=7,
        batch_size=256,
        rounds=8,
        use_greedy=True,
        index_form="mirrored",
        select_bit_source="path",
        values_only=True,
        packet_groups=2,
        packet_levels=3,
        transform=["packet-grandchild-bank"],
        packet_grandchild_bank_sites=[[7, 1]],
        use_git_sha=False,
        verbose=False,
    )
    graph = unplaced_graph(options, tmp_path / "mixed.ssa.json")
    ops = graph["ssa_ops"]
    bank_stores = [op for op in ops if op["opcode"] == "store" and (op.get("region") or {}).get("round") == 7]
    assert len(bank_stores) == 32
    assert {op["region"]["group"] for op in bank_stores} == {1}
    assert any(
        op["opcode"] == "select_choice" and (op.get("region") or {}).get("round") == 7 and op["region"]["group"] == 0
        for op in ops
    )
    with pytest.raises(ValueError, match="no legal grandchild bank site"):
        unplaced_graph(options | {"packet_grandchild_bank_sites": [[7, 1], [7, 2]]}, tmp_path / "unavailable.ssa.json")


def test_grandchild_site_plan_roundtrip_and_conflicts():
    sites = [[7, 3], [7, 0]]
    plan = {
        "access": ["bits-flow"] * 5 + ["gather"] * 3,
        "packet_grandchild_bank_sites": sites,
        "transform": ["packet-grandchild-bank"],
    }
    kwargs = args_to_build_kwargs(forest_height=7, batch_size=256, rounds=8, emission_plan=plan)
    assert kwargs["packet_grandchild_bank_sites"] == [(7, 0), (7, 3)]
    assert seed_memory_options(plan, EMISSION_DEFAULTS, TRANSFORM_RULES)["packet_grandchild_bank_sites"] == sites
    recorded = json.loads(kwargs["run_options_json"])
    assert recorded["packet_grandchild_bank_sites"] == [[7, 0], [7, 3]]
    with pytest.raises(ValueError, match="without a bank limit"):
        args_to_build_kwargs(
            forest_height=7, batch_size=256, rounds=8, emission_plan=plan | {"packet_grandchild_bank_limit": 1}
        )


@pytest.mark.parametrize("nested", [False, True])
def test_shared_sink_survives_seed_and_run_options(nested):
    key = "packet_grandchild_shared_sink"
    config = {"transform": ["packet-grandchild-bank"], key: True}
    plan = {"access": ["bits-flow"] * 5 + ["gather"] * 3, "transform": config["transform"]}
    if nested:
        plan["build_options"] = config
    else:
        plan.update(config)
    seed = seed_memory_options(plan, EMISSION_DEFAULTS, TRANSFORM_RULES)
    assert seed[key] is True
    kwargs = args_to_build_kwargs(forest_height=7, batch_size=256, rounds=8, emission_plan=plan)
    assert kwargs[key] is True
    assert json.loads(kwargs["run_options_json"])[key] is True
    override = args_to_build_kwargs(forest_height=7, batch_size=256, rounds=8, emission_plan=plan, **{key: False})
    assert override[key] is False


@pytest.mark.parametrize("preparation", [[], ["pack-xor"]], ids=["canonical", "distributed-xor"])
@pytest.mark.parametrize("exchange", [False, True])
def test_child_and_grandchild_bank_choice_is_structural(tmp_path, exchange, preparation):
    options = dict(
        forest_height=7,
        batch_size=256,
        rounds=8,
        use_greedy=True,
        index_form="mirrored",
        select_bit_source="path",
        values_only=True,
        packet_groups=4,
        packet_levels=3,
        transform=[*preparation, "packet-grandchild-bank"],
        packet_grandchild_shared_sink=True,
        packet_child_shared_bank_sites=[[6, 1], [6, 2]],
        packet_child_exchanged_bank_sites=[[6, 1], [6, 2]] if exchange else [],
        use_git_sha=False,
        verbose=False,
    )
    graph = unplaced_graph(options, tmp_path / "joint.ssa.json")
    child_stores = [
        op for op in graph["ssa_ops"] if op["opcode"] == "store" and (op.get("region") or {}).get("round") == 6
    ]
    for group in (1, 2):
        assert sum(op["region"].get("group") == group for op in child_stores) == 16
    assert len(child_stores) == 32
    for group in (1, 2):
        child, descendant = (
            [
                op
                for op in graph["ssa_ops"]
                if (op.get("region") or {}).get("round") == r and op["region"].get("group") == group
            ]
            for r in (6, 7)
        )
        (first_route,) = [op for op in child if op["opcode"] == "vselect"]
        second, both = [op for op in descendant if op["opcode"] == "vselect"]
        assert both["srcs"][1]["VReg"]["id"] == int(first_route["dest"][1:-2])
        expected = list(reversed(first_route["srcs"][1:])) if exchange else first_route["srcs"][1:]
        assert second["srcs"][1:] == expected
        child_read, grandchild_read = (
            [op for op in group_ops if op["opcode"] == "vload"][-1] for group_ops in (child, descendant)
        )
        assert (child_read["srcs"][0] != grandchild_read["srcs"][0]) == exchange
    with pytest.raises(ValueError, match="no matching banked packet children"):
        unplaced_graph(
            options | {"packet_child_shared_bank_sites": [[6, 5]], "packet_child_exchanged_bank_sites": []},
            tmp_path / "unmatched.ssa.json",
        )
    with pytest.raises(ValueError, match="distinct"):
        args_to_build_kwargs(**(options | {"packet_child_shared_bank_sites": [[6, 1], [6, 1]]}))
    with pytest.raises(ValueError, match="require selected"):
        args_to_build_kwargs(**(options | {"packet_child_exchanged_bank_sites": [[6, 3]]}))


def test_shared_child_bank_sites_survive_refinement_and_replay():
    key = "packet_child_shared_bank_sites"
    sites = [[6, 1], [6, 2]]
    options = {"transform": ["packet-grandchild-bank"], key: sites}
    plan = {"access": ["bits-flow"] * 5 + ["gather"] * 3, "transform": options["transform"], "build_options": options}
    assert seed_memory_options(plan, EMISSION_DEFAULTS, TRANSFORM_RULES)[key] == sites
    kwargs = args_to_build_kwargs(forest_height=7, batch_size=256, rounds=8, emission_plan=plan)
    assert kwargs[key] == [(6, 1), (6, 2)]
    assert json.loads(kwargs["run_options_json"])[key] == sites


def test_exchanged_child_sites_are_replayable_and_require_fixed_routing(tmp_path):
    key = "packet_child_exchanged_bank_sites"
    sites = [[6, 1]]
    options = {
        "forest_height": 7,
        "batch_size": 256,
        "rounds": 8,
        "use_greedy": True,
        "index_form": "mirrored",
        "select_bit_source": "path",
        "values_only": True,
        "packet_groups": 4,
        "packet_levels": 3,
        "transform": ["packet-grandchild-bank"],
        "packet_grandchild_shared_sink": True,
        "packet_child_shared_bank_sites": [[6, 1], [6, 2]],
        key: sites,
    }
    plan = {"access": ["bits-flow"] * 5 + ["gather"] * 3, "build_options": options}
    assert seed_memory_options(plan, EMISSION_DEFAULTS, TRANSFORM_RULES)[key] == sites
    kwargs = args_to_build_kwargs(**options, emission_plan=plan)
    assert kwargs[key] == [(6, 1)]
    assert json.loads(kwargs["run_options_json"])[key] == sites
    with pytest.raises(ValueError, match="distinct"):
        args_to_build_kwargs(**(options | {key: sites * 2}))
    with pytest.raises(ValueError, match="models shared child routing"):
        args_to_build_kwargs(**options, packet_grandchild_cpsat_choice=True)
    with pytest.raises(ValueError, match="require fixed ordinary store routing"):
        unplaced_graph(options | {"packet_bank_payload_select_groups": [1]}, tmp_path / "payload.json")
    mixed = unplaced_graph(options | {"packet_child_dedicated_bank": True}, tmp_path / "mixed.json")
    reloads = {}
    for op in mixed["ssa_ops"]:
        region = op.get("region") or {}
        if op["opcode"] == "vload" and region.get("group") in {1, 2} and region.get("round") in {6, 7}:
            reloads[region["round"], region["group"]] = op["srcs"][0]
    assert len(reloads) == 4
    assert reloads[6, 1] != reloads[7, 1]
    assert reloads[6, 2] != reloads[7, 2]
    assert reloads[6, 1] != reloads[6, 2]


@pytest.mark.parametrize("nested", [False, True])
def test_reload_bank_count_survives_seed_and_run_options(nested):
    key = "packet_grandchild_reload_banks"
    transform = ["packet-grandchild-bank"]
    plan = {"access": ["bits-flow"] * 5 + ["gather"] * 3, "transform": transform}
    if nested:
        plan["build_options"] = {"transform": transform, key: 1}
    else:
        plan[key] = 1
    seed = seed_memory_options(plan, EMISSION_DEFAULTS, TRANSFORM_RULES)
    assert seed[key] == 1
    opts = dict(forest_height=7, batch_size=256, rounds=8, emission_plan=plan)
    kwargs = args_to_build_kwargs(**opts)
    assert kwargs[key] == json.loads(kwargs["run_options_json"])[key] == 1
    assert args_to_build_kwargs(**opts, **{key: 4})[key] == 4


@pytest.mark.parametrize(
    "count,transform",
    [(0, ["packet-grandchild-bank"]), (True, ["packet-grandchild-bank"]), (1, None)],
)
def test_reload_bank_count_refuses_invalid_options(count, transform):
    with pytest.raises(ValueError, match="packet_grandchild_reload_banks"):
        args_to_build_kwargs(transform=transform, packet_grandchild_reload_banks=count)


@pytest.mark.deep
@pytest.mark.parametrize(("seed_bounded", "mixed"), [(False, False), (True, False), (False, True)])
def test_cpsat_bank_choice_replays_in_the_fixed_native_emitter(tmp_path, seed_bounded, mixed):
    options = dict(
        forest_height=7,
        batch_size=256,
        rounds=8,
        use_greedy=True,
        index_form="mirrored",
        select_bit_source="path",
        values_only=True,
        packet_groups=4,
        packet_levels=3,
        transform=["pack-xor", "packet-grandchild-bank"],
        packet_grandchild_shared_sink=True,
        packet_grandchild_cpsat_choice=True,
        packet_grandchild_cpsat_seed_bounded=seed_bounded,
        packet_child_shared_bank_sites=[[6, 1], [6, 2]],
        use_git_sha=False,
        verbose=False,
    )
    if mixed:
        options.update(packet_bank_payload_select_groups=[0], packet_bank_register_select_groups=[1])
    chosen = unplaced_graph(options, tmp_path / "chosen.ssa.json")
    choices = chosen["packet_bank_selection"]
    assert 1 <= choices["reload_cap"] <= 4
    assert choices["seed_reload_cap"] == 4
    if seed_bounded:
        assert 0 < len(choices["child_sites"]) <= choices["child_route_budget"] == 2
    else:
        assert choices["child_route_budget"] is None
        assert max(len(candidate["child_sites"]) for candidate in choices["portfolio"]) > 2
        assert (
            max(candidate["source_order_route_scratch_words"] for candidate in choices["portfolio"])
            > (choices["seed_route_scratch_words"])
        )
    fixed = unplaced_graph(
        options
        | {
            "packet_grandchild_cpsat_choice": False,
            "packet_grandchild_cpsat_seed_bounded": False,
            "packet_grandchild_reload_banks": choices["reload_cap"],
            "packet_child_shared_bank_sites": choices["child_sites"],
        },
        tmp_path / "fixed.ssa.json",
    )
    assert chosen["ssa_ops"] == fixed["ssa_ops"]


def test_cpsat_bank_choice_requires_the_native_transform():
    with pytest.raises(ValueError, match="packet_grandchild_cpsat_choice"):
        args_to_build_kwargs(packet_grandchild_cpsat_choice=True)


def test_cpsat_bank_choice_refuses_graph_specific_solver_options():
    import scheduler_rs

    options = dict(forest_height=7, n_nodes=255, batch_size=256, rounds=8, packet_grandchild_cpsat_choice=True)
    with pytest.raises(ValueError, match="fixed bank plan"):
        scheduler_rs.build_tick_tock_kernel_ssa(**options, forced_shifts=[41])
    with pytest.raises(ValueError, match="fixed bank plan"):
        scheduler_rs.build_tick_tock_kernel_ssa(
            **options,
            use_cpsat=True,
            cpsat_tuning_json='{"makespan_lower_bound":{"value":500}}',
        )


def test_dedicated_child_and_sink_options_replay():
    plan = {
        "access": ["bits-flow"] * 5 + ["gather"] * 3,
        "transform": ["packet-grandchild-bank"],
        "packet_grandchild_shared_sink": True,
        "packet_child_shared_bank_sites": [[6, 1]],
        "packet_child_dedicated_bank": True,
        "relax_dead_sink_waw": True,
        "allow_ordered_store_ties": True,
        "packet_grandchild_reload_banks": 1,
    }
    seed = seed_memory_options(plan, EMISSION_DEFAULTS, TRANSFORM_RULES)
    kwargs = args_to_build_kwargs(forest_height=7, batch_size=256, rounds=8, emission_plan=plan)
    recorded = json.loads(kwargs["run_options_json"])
    for key in ("packet_child_dedicated_bank", "relax_dead_sink_waw", "allow_ordered_store_ties"):
        assert seed[key] is kwargs[key] is recorded[key] is True
    cap = "packet_grandchild_reload_banks"
    assert seed[cap] == kwargs[cap] == recorded[cap] == 1
    with pytest.raises(ValueError, match="requires"):
        args_to_build_kwargs(packet_child_dedicated_bank=True)
