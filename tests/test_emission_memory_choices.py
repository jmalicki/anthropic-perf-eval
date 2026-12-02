import multiprocessing

import pytest

from scripts import emission_memory_choices as memory
from scripts.emission_tree_prefixes import CAPACITY, propose
from solver.emission_plan import expand_plan, plan_document


def test_memory_solver_combines_modes_and_obeys_index_buffer():
    choices = memory.MemoryChoices(32, 2, memory.REWRITES + memory.TERMINALS, True)
    opts = {
        "packet_groups": 4,
        "raw_root_groups": 6,
        "shallow_packet_groups": [0, 1],
        "packet_levels": 3,
        "packet_layout": "packed",
        "packet_third_level_groups": 3,
        "transform": ["early-branch-bit", "memory-forward", "fused-load-window", "pure-cse", "route-lanes-bank-one"],
    }
    seed = choices.encode(opts)
    assert choices.decode(seed) == opts
    history = [{"point": list(seed), "simulator_cycles": 100, "demand": dict.fromkeys(CAPACITY, 20)}]
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        for _ in range(3):
            point, _, status = pool.apply(propose, (seed, 32, history, list(range(len(seed))), "pairs", choices))
            trial = choices.decode(point)
            assert status in ("OPTIMAL", "FEASIBLE")
            assert point != seed
            rules = trial["transform"] or []
            assert list(rules) == [rule for rule in choices.rules if rule in rules]
            assert len(set(rules) & set(memory.TERMINALS)) <= 1
            if trial["packet_layout"] == "aligned":
                assert not trial["shallow_packet_groups"]
            if trial["packet_levels"] == 3:
                assert 0 <= trial["packet_third_level_groups"] <= trial["packet_groups"]
            assert sum(x != y for x, y in zip(seed, point)) > 1
            history.append({"point": list(point), "scratch_exceeded": True})


def test_refine_honors_plan_precedence_and_direct_replay():
    from kernel_build_args import emission_options

    rows = [["bits-flow" if i in (0, 11) else "gather"] * 32 for i in range(16)]
    doc = plan_document(
        rows,
        10,
        packet_levels=3,
        transform=["memory-forward"],
        build_options={"packet_levels": 2, "transform": ["fused-load-window"]},
    )
    defaults = dict.fromkeys((*memory.PACKET_MODES, "transform"))
    opts = memory.seed_memory_options(doc, defaults, memory.REWRITES)
    assert opts == {"packet_levels": 3, "transform": ["memory-forward"]}
    import pytest

    with pytest.raises(ValueError, match="packet_levels is unavailable"):
        memory.seed_memory_options(doc, {"transform": None}, memory.REWRITES)
    assert expand_plan(doc, 16, 32, 10) == rows
    for override, expected in ((None, ["memory-forward"]), (["fused-load-window"], ["fused-load-window"])):
        args = {"emission_plan": doc, "transform": override}
        replay = emission_options(args.get)
        assert replay["transform"] == expected
        assert replay["emission_plan"] == rows


def test_refine_preserves_native_address_options_on_direct_rebuild():
    from kernel_build_args import EMISSION_DEFAULTS, TRANSFORM_RULES, emission_options

    rows = [["bits-flow" if i in (0, 11) else "gather"] * 32 for i in range(16)]
    transforms = ["header-read", "pointer-increments"]
    options = {"pointer_immediate_limit": 4, "retain_index_header_lane": True}
    plan = plan_document(
        rows,
        10,
        transform=transforms,
        pointer_immediate_limit=4,
        build_options=options | {"pointer_immediate_limit": 2},
    )
    expected = options | {"transform": transforms}
    for doc in (plan, plan_document(rows, 10, **expected, build_options=expected)):
        seed = memory.seed_memory_options(doc, EMISSION_DEFAULTS, TRANSFORM_RULES)
        assert seed == expected
        assert memory.without_graph_choices(seed) == expected
        rebuilt = emission_options({"emission_plan": doc}.get)
        assert {key: rebuilt[key] for key in expected} == expected
        override = emission_options(
            {
                "emission_plan": doc,
                "pointer_immediate_limit": 0,
                "retain_index_header_lane": False,
            }.get
        )
        assert override["pointer_immediate_limit"] == 0
        assert override["retain_index_header_lane"] is False


def test_refine_preserves_deep_pointer_controls():
    from kernel_build_args import EMISSION_DEFAULTS, TRANSFORM_RULES, emission_options

    prefix = [0] * 7 + [4] + [0] * 8
    rows = [["bits-flow" if round in (0, 11) else "gather"] * 32 for round in range(16)]
    doc = plan_document(
        rows,
        10,
        deep_pointer_mode="scalar",
        build_options={"deep_pointer_mode": "window", "deep_pointer_prefix": prefix},
    )
    options = memory.seed_memory_options(doc, EMISSION_DEFAULTS, TRANSFORM_RULES)
    assert options == {"deep_pointer_mode": "scalar", "deep_pointer_prefix": prefix}
    replay = emission_options({"emission_plan": doc}.get)
    assert {key: replay[key] for key in options} == options


def test_refine_preserves_shared_route_for_seed_replay_only(monkeypatch):
    from kernel_build_args import EMISSION_DEFAULTS, TRANSFORM_RULES

    rows = [["gather"] * 32 for _ in range(16)]
    route = [1, 3, 1]
    doc = plan_document(rows, 10, transform=[memory.SHARED_ROUTE_RULE], shared_route=route)
    seed = memory.seed_memory_options(doc, EMISSION_DEFAULTS, TRANSFORM_RULES)
    assert seed == {"transform": [memory.SHARED_ROUTE_RULE], memory.SHARED_ROUTE: route}
    assert memory.without_graph_choices(seed) == {"transform": None, memory.SHARED_ROUTE: None}
    calls = []

    def measure(_, opts, _deep):
        calls.append(opts)
        return {"simulator_cycles": 100, "demand": dict.fromkeys(CAPACITY, 20)}

    monkeypatch.setattr(memory, "measure", measure)
    memory.search(rows, seed, 1)
    assert calls[0] == seed
    assert len(calls) == 2
    assert memory.SHARED_ROUTE_RULE not in (calls[1]["transform"] or [])
    assert calls[1][memory.SHARED_ROUTE] is None


def test_route_candidates_ignore_the_scoring_only_seed():
    rule = "route-lanes-bank-one"
    choices = memory.MemoryChoices(32, 2, (rule,), False, route_sites=True)
    opts = {"transform": [rule], memory.PACK_XOR_PREFIX: [1]}
    row = {"point": choices.encode(opts), "build_options": opts, "route_lane_sites": [0, 83], "skip_nogood": True}
    assert choices.route_candidates([row]) == []


def test_stage_one_screen_reads_legacy_and_multi_stage_traces():
    from scripts.screen_stage1_trace import memory_stage

    seed = {"source": "seed", "plan": {"access": ["bits"]}, "simulator_cycles": 953}
    local = {"source": "local 1", "plan": {"access": ["gather"]}, "simulator_cycles": 955}
    rewrite = {"source": "rewrites", "best_cycles": 951, "proposals": ["rewrite"]}
    memory = {"source": "memory", "proposals": ["memory"]}
    assert memory_stage([seed, memory]) == (seed["plan"], memory["proposals"])
    assert memory_stage([seed, local, rewrite, memory]) == (seed["plan"], memory["proposals"])
    assert memory_stage([seed, local, rewrite, memory | {"plan": local["plan"]}]) == (
        local["plan"],
        memory["proposals"],
    )


def test_memory_search_measures_only_supported_variants_and_retains_incumbent(monkeypatch):
    import kernel_build_args

    monkeypatch.setattr(kernel_build_args, "TRANSFORM_RULES", ["memory-forward", "hash-merge"])
    monkeypatch.setattr(kernel_build_args, "EMISSION_DEFAULTS", {"transform": None})
    rows = [["gather"] * 32 for _ in range(16)]
    seen = []
    base = {"packet_groups": 2, "values_only": False}

    def measure(_, opts, deep):
        assert opts["values_only"] is False
        assert not set(memory.PACKET_MODES) & opts.keys()
        transforms = opts.get("transform") or []
        assert transforms in ([], ["memory-forward"])
        seen.append((deep, transforms))
        if deep > 2:
            return {"scratch_exceeded": True}
        return {"simulator_cycles": 95 if deep == 2 and transforms else 100, "demand": dict.fromkeys(CAPACITY, 20)}

    monkeypatch.setattr(memory, "measure", measure)
    initial, _ = memory.search(rows, base, 0)
    assert initial == base
    winner, trace = memory.search(rows, base, 2, ("root",))
    assert trace["seed_cycles"] == 100 and trace["best_cycles"] == 95
    assert winner["transform"] == ["memory-forward"]
    assert all(deep == 2 for deep, _ in seen)
    assert any(r["solver_status"] for r in trace["proposals"][1:])


def test_cp_sat_proposes_mixed_early_prefixes_and_keeps_measured_winner(monkeypatch):
    import kernel_build_args

    monkeypatch.setattr(kernel_build_args, "TRANSFORM_RULES", [memory.EARLY_RULE])
    monkeypatch.setattr(kernel_build_args, "EMISSION_DEFAULTS", {"transform": None, memory.EARLY_GROUPS: None})
    rows = [["gather"] * 32 for _ in range(16)]

    def measure(_, opts, deep):
        requested = opts.get(memory.EARLY_GROUPS) or [0] * 16
        applied = [(r, g) for r in (7, 8, 9) for g in range(requested[r])]
        return {
            "simulator_cycles": 91 if applied else 100,
            "demand": dict.fromkeys(CAPACITY, 20),
            "early_branch_bit_sites": applied,
        }

    monkeypatch.setattr(memory, "measure", measure)
    winner, trace = memory.search(rows, {"packet_groups": 2}, 1)
    sample = trace["proposals"][1]
    prefixes = winner[memory.EARLY_GROUPS]
    assert winner["transform"] == [memory.EARLY_RULE]
    assert len(prefixes) == 16 and any(0 < prefixes[r] < 32 for r in (7, 8, 9))
    assert sample["origin"] == "cp_sat_mixed" and sample["solver_status"]
    assert sample["predicted_cycles"] == 100 and sample["simulator_cycles"] == 91
    assert sample["early_branch_bit_requested"] == sum(prefixes)
    assert sample["early_branch_bit_applied"] == len(sample["early_branch_bit_sites"]) > 0
    doc = plan_document(rows, 10, **winner)
    assert memory.seed_memory_options(doc, kernel_build_args.EMISSION_DEFAULTS, kernel_build_args.TRANSFORM_RULES) == {
        "transform": [memory.EARLY_RULE],
        memory.EARLY_GROUPS: prefixes,
    }
    choices = memory.MemoryChoices(32, 2, (), False, 16)
    assert choices.decode(choices.encode(winner)) == winner


def test_cold_calibration_measures_each_policy_at_seed_coverage(monkeypatch):
    import kernel_build_args

    rules = ["memory-forward", "fused-load-window", "coalesce-loads", "memory-bank-select"]
    monkeypatch.setattr(kernel_build_args, "TRANSFORM_RULES", rules)
    monkeypatch.setattr(kernel_build_args, "EMISSION_DEFAULTS", {"transform": None})
    rows = [["gather"] * 32 for _ in range(16)]

    def measure(_, opts, deep):
        assert deep == 20
        rule = opts.get("transform")
        improved = rule == ["coalesce-loads"] and opts["raw_root_groups"] == 17
        return {"simulator_cycles": 951 if improved else 953, "demand": dict.fromkeys(CAPACITY, 20)}

    monkeypatch.setattr(memory, "measure", measure)
    winner, trace = memory.search(rows, {"packet_groups": 20, "raw_root_groups": 17}, 4, ("root",))
    assert winner["transform"] == ["coalesce-loads"]
    assert trace["best_cycles"] == 951
    assert [sample["build_options"]["transform"] for sample in trace["proposals"][1:4]] == [
        [rule] for rule in rules[:3]
    ]
    assert all(
        p["origin"] == "cp_sat_calibration" and p["build_options"]["raw_root_groups"] == 17
        for p in trace["proposals"][1:4]
    )
    assert len(trace["proposals"]) == 5


def test_cp_sat_tunes_a_reported_route_slot_and_persists_it(monkeypatch):
    import kernel_build_args

    bank = "route-lanes-bank-one"
    monkeypatch.setattr(kernel_build_args, "TRANSFORM_RULES", [bank])
    monkeypatch.setattr(kernel_build_args, "EMISSION_DEFAULTS", {"transform": None, memory.ROUTE_SITE: None})
    rows = [["gather"] * 32 for _ in range(16)]

    def measure(_, opts, deep):
        if opts.get("transform") != [bank]:
            assert opts.get(memory.ROUTE_SITE) is None
            return {"simulator_cycles": 953, "demand": dict.fromkeys(CAPACITY, 20)}
        site = opts.get(memory.ROUTE_SITE) or 0
        assert (deep, opts.get("raw_root_groups", 0)) == (9, 3)
        assert site in (0, 83)
        return {
            "simulator_cycles": 951 if site == 83 else 952,
            "demand": dict.fromkeys(CAPACITY, 20),
            "route_lane_sites": [0, 83],
            "route_lane_selected": site,
        }

    monkeypatch.setattr(memory, "measure", measure)
    winner, trace = memory.search(rows, {"packet_groups": 9, "raw_root_groups": 3}, 2)
    assert winner[memory.ROUTE_SITE] == 83 and trace["best_cycles"] == 951
    assert [p["origin"] for p in trace["proposals"]] == ["seed", "cp_sat_calibration", "cp_sat_route_site"]
    doc = plan_document(rows, 10, **winner)
    assert memory.seed_memory_options(doc, kernel_build_args.EMISSION_DEFAULTS, kernel_build_args.TRANSFORM_RULES) == {
        "transform": [bank],
        memory.ROUTE_SITE: 83,
    }
    replay, replay_trace = memory.search(rows, winner, 0)
    assert replay == winner and replay_trace["seed_cycles"] == 951


def test_cp_sat_selects_expression_classes_and_roundtrips_mask(monkeypatch):
    import kernel_build_args

    monkeypatch.setattr(kernel_build_args, "TRANSFORM_RULES", [memory.CSE_RULE])
    monkeypatch.setattr(
        kernel_build_args,
        "EMISSION_DEFAULTS",
        {"transform": None, memory.CSE_CLASSES: None, memory.CSE_SIGNATURE: None},
    )
    rows = [["gather"] * 32 for _ in range(16)]
    signature = "incumbent-pipeline"

    def measure(_, opts, deep):
        score = {"simulator_cycles": 100, "demand": dict.fromkeys(CAPACITY, 20)}
        if opts.get("transform") != [memory.CSE_RULE]:
            return score
        assert deep == 12
        selection = opts.get(memory.CSE_CLASSES)
        if selection is None:
            selection = [7, 40]
            cycles = 99
        else:
            assert opts[memory.CSE_SIGNATURE] == signature
            cycles = 90 if selection == [7] else 104
        return score | {
            "simulator_cycles": cycles,
            "pure_cse_selected": selection,
            "pure_cse_signature": signature,
            "pure_cse_candidates": [(7, 4, 1, 3), (40, 1, 8, 100)],
        }

    monkeypatch.setattr(memory, "measure", measure)
    winner, trace = memory.search(rows, {"packet_groups": 12}, 2)
    assert winner[memory.CSE_CLASSES] == [7] and trace["best_cycles"] == 90
    assert [p["origin"] for p in trace["proposals"]] == ["seed", "cp_sat_calibration", "cp_sat_cse_classes"]
    assert trace["proposals"][-1]["predicted_cycles"] > 90
    doc = plan_document(rows, 10, **winner)
    assert memory.seed_memory_options(doc, kernel_build_args.EMISSION_DEFAULTS, kernel_build_args.TRANSFORM_RULES) == {
        "transform": [memory.CSE_RULE],
        memory.CSE_CLASSES: [7],
        memory.CSE_SIGNATURE: signature,
    }
    replay, replay_trace = memory.search(rows, winner, 0)
    assert replay == winner and replay_trace["seed_cycles"] == 90


def test_cse_discovery_falls_back_to_no_share_when_sharing_all_exceeds_scratch(monkeypatch):
    import kernel_build_args

    monkeypatch.setattr(kernel_build_args, "TRANSFORM_RULES", [memory.CSE_RULE])
    monkeypatch.setattr(
        kernel_build_args,
        "EMISSION_DEFAULTS",
        {"transform": None, memory.CSE_CLASSES: None, memory.CSE_SIGNATURE: None},
    )
    rows = [["gather"] * 32 for _ in range(16)]

    def measure(_, opts, deep):
        score = {"simulator_cycles": 100, "demand": dict.fromkeys(CAPACITY, 20)}
        if opts.get("transform") != [memory.CSE_RULE]:
            return score
        selection = opts.get(memory.CSE_CLASSES)
        if selection is None:
            return {"scratch_exceeded": True}
        return score | {
            "simulator_cycles": 99 if selection else 100,
            "pure_cse_selected": selection,
            "pure_cse_signature": "same",
            "pure_cse_candidates": [(0, 1, 1, 2), (1, 1, 1, 2)],
        }

    monkeypatch.setattr(memory, "measure", measure)
    winner, trace = memory.search(rows, {}, 3)
    assert len(winner[memory.CSE_CLASSES]) == 1
    assert trace["best_cycles"] == 99
    assert [p["origin"] for p in trace["proposals"]] == [
        "seed",
        "cp_sat_calibration",
        "cse_discovery",
        "cp_sat_cse_classes",
    ]


def test_cse_exploration_uses_distinct_mask_cardinalities():
    entries = [(i, 1, 1, i + 1) for i in range(8)]
    history = [
        {
            "point": [1],
            "simulator_cycles": 100,
            "build_options": {"transform": [memory.CSE_RULE]},
            "pure_cse_signature": "exact",
            "pure_cse_candidates": entries,
            "pure_cse_selected": list(range(8)),
        }
    ]
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        for strategy, count in (("balanced", 4), ("sparse", 2), ("dense", 6)):
            _, opts, _, status = pool.apply(memory.propose_cse, (history, strategy))
            assert len(opts[memory.CSE_CLASSES]) == count and status in ("OPTIMAL", "FEASIBLE")
            assert opts[memory.CSE_SIGNATURE] == "exact"


@pytest.mark.parametrize("subset", [False, True])
def test_refine_scopes_graph_choices_to_incumbent_and_persists_winning_options(monkeypatch, tmp_path, subset):
    import json
    import sys
    from types import SimpleNamespace

    import kernel_build_args
    from scripts import emission_refine as refine
    from scripts import emission_tree_prefixes as prefixes

    route = "route-lanes-bank-one"
    rules = [memory.CSE_RULE, route]
    route_key = memory.ROUTE_SUBSET if subset else memory.ROUTE_SITE
    selectors = {memory.CSE_CLASSES: [7], memory.CSE_SIGNATURE: "seed", route_key: [3, 1] if subset else 3}
    monkeypatch.setattr(kernel_build_args, "TRANSFORM_RULES", rules)
    monkeypatch.setattr(
        kernel_build_args, "EMISSION_DEFAULTS", dict.fromkeys(("transform", "packet_layout", *selectors))
    )
    monkeypatch.setitem(sys.modules, "scheduler_rs", SimpleNamespace(ScratchBudgetExceeded=MemoryError))
    import generate_ssa_kernel

    monkeypatch.setitem(
        sys.modules,
        "generate_ssa_kernel",
        SimpleNamespace(
            CycleAccountingError=generate_ssa_kernel.CycleAccountingError,
            scored_cycle_counts=lambda instrs, stats, **kwargs: {
                "cycles": instrs.cycles,
                "scheduled_cycles": stats["cycles"],
                "empty_bundles": 0,
                "verified_shape": True,
                "cycle_format": 2,
            },
            cycle_breakdown=generate_ssa_kernel.cycle_breakdown,
        ),
    )
    table = SimpleNamespace(to_json=lambda: {}, predict=lambda rows: {})
    monkeypatch.setattr(refine.es, "load_or_calibrate", lambda *args: table)
    monkeypatch.setattr(refine.es, "issue_demand", lambda _: dict.fromkeys(("load", "flow", "compute"), 0))
    seed = [["bits-flow" if i % 11 <= 4 else "gather"] * 32 for i in range(16)]
    changed = [row.copy() for row in seed]
    changed[1] = ["gather"] * 32
    plan = plan_document(seed, 10, transform=rules, packet_layout="aligned", **selectors)
    seed_path = tmp_path / "seed.json"
    seed_path.write_text(json.dumps(plan))

    class Pool:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def apply(self, *args):
            return {"rows": changed, "status": "optimal", "solves": [], "objective": 1}

    monkeypatch.setattr(refine.multiprocessing, "get_context", lambda _: SimpleNamespace(Pool=lambda _: Pool()))
    for phase in ("local", "legacy"):
        for improved in (False, True):
            scored = 90 if improved else 100

            def score(rows, options):
                if options.get(memory.CSE_CLASSES) is None:
                    assert options["transform"] == [route]
                    assert options["packet_layout"] == ("packed" if phase == "legacy" else "aligned")
                    assert options[memory.CSE_SIGNATURE] is None and options[route_key] is None
                    return (scored if rows == changed or options.get("raw_root_groups") == 1 else 105, [])
                assert rows == seed and options["transform"] == rules and options["packet_layout"] == "aligned"
                assert all(options[key] == value for key, value in selectors.items())
                return 100, []

            def verify(options, **_):
                doc = json.loads(open(options["emission_plan"]).read())
                cycles, _ = score(expand_plan(doc, 16, 32, 10), doc["build_options"])
                assert all(doc[key] == options[key] for key in ("transform", *selectors))
                return {
                    "cycles": cycles,
                    "simulator_cycles": cycles,
                    "scheduled_cycles": cycles - 2,
                    "empty_bundles": 0,
                    "verified_shape": True,
                    "cycle_format": 2,
                }

            def search(rows, options, *_):
                assert rows == seed and score(rows, options)[0] == 105
                return options | {"raw_root_groups": 1}, {"seed_cycles": 105, "best_cycles": scored}

            # The first simulator return item is cycles, while issue offsets
            # use the iterable schedule itself.
            class Schedule(list):
                def __init__(self, cycles):
                    super().__init__()
                    self.cycles = cycles

            def build(emission_plan, **options):
                cycles, _ = score(emission_plan, options)
                requested = options.get(route_key)
                stats = {"budget_exceeded": False, "cycles": cycles - 2}
                if subset:
                    stats["route_lane_selected_sites"] = sorted(requested) if requested is not None else None
                else:
                    stats["route_lane_selected"] = requested
                return Schedule(cycles), stats

            monkeypatch.setattr(kernel_build_args, "build_kernel_with_args", build)
            monkeypatch.setattr(refine.pinned, "build", verify)
            monkeypatch.setattr(prefixes, "search", search)
            out = tmp_path / f"{phase}-{improved}.json"
            flags = ["--budget", "1"] if phase == "local" else ["--budget", "0", "--tree-prefix-budget", "1"]
            assert refine.main(["--seed-plan", str(seed_path), "--out", str(out), *flags]) == 0
            doc = json.loads(out.read_text())
            assert doc["transform"] == ([route] if improved else rules)
            assert {key: doc[key] for key in selectors} == (dict.fromkeys(selectors) if improved else selectors)

    plan[route_key] = [0] if subset else 0
    seed_path.write_text(json.dumps(plan))
    monkeypatch.setattr(
        kernel_build_args,
        "build_kernel_with_args",
        lambda **_: (Schedule(100), {"budget_exceeded": False, "cycles": 98, "route_lane_selected": None}),
    )
    with pytest.raises(
        ValueError, match=r"scratch route sites \[0\] did not apply" if subset else "route lane site 0 did not apply"
    ):
        refine.main(["--seed-plan", str(seed_path), "--out", str(tmp_path / "refused.json"), "--budget", "0"])


def test_pack_xor_seed_round_trips_and_clears_with_graph_choices(monkeypatch):
    import kernel_build_args

    rows = [["bits" if i in (0, 11) else "gather"] * 32 for i in range(16)]
    prefix = [0, 0, 0, 0, 0, 0, 16]
    options = {
        "transform": [memory.CSE_RULE, memory.PACK_XOR_RULE],
        memory.PACK_XOR_PREFIX: prefix,
        memory.CSE_CLASSES: [2],
        memory.CSE_SIGNATURE: "discovery",
    }
    doc = plan_document(rows, 10, build_options=options, **options)
    seed = memory.seed_memory_options(doc, kernel_build_args.EMISSION_DEFAULTS, kernel_build_args.TRANSFORM_RULES)
    assert seed == options
    emitted = kernel_build_args.emission_options({"emission_plan": doc}.get)
    assert emitted[memory.PACK_XOR_PREFIX] == prefix

    def measure(_, opts, deep):
        assert opts == seed
        return {
            "simulator_cycles": 945,
            "pure_cse_selected": [2],
            "pure_cse_signature": "discovery",
            "pure_cse_candidates": [(2, 1, 1, 1)],
        }

    monkeypatch.setattr(memory, "measure", measure)
    winner, trace = memory.search(rows, seed, 0)
    assert winner == seed
    assert trace["best_cycles"] == 945
    assert memory.without_graph_choices(winner) == dict.fromkeys(options)
    assert winner[memory.PACK_XOR_PREFIX] == prefix


def test_seed_address_forms_preserved_only_for_same_graph():
    import kernel_build_args
    from scripts import emission_memory_choices as memory

    plan = {"build_options": {"address_forms": {"123": "b", "456": "c"}}}
    options = memory.seed_memory_options(plan, kernel_build_args.EMISSION_DEFAULTS, kernel_build_args.TRANSFORM_RULES)
    assert options["address_forms"] == {"123": "b", "456": "c"}
    assert memory.without_graph_choices(options)["address_forms"] is None
    assert options["address_forms"] == {"123": "b", "456": "c"}


def test_memory_search_keeps_seed_address_forms_but_drops_them_on_proposal(monkeypatch):
    import kernel_build_args
    from scripts import emission_memory_choices as memory

    monkeypatch.setattr(kernel_build_args, "TRANSFORM_RULES", [])
    seen = []

    def fake_measure(rows, opts, count):
        seen.append(dict(opts))
        return {"simulator_cycles": 100 if len(seen) == 1 else 101, "demand": dict.fromkeys(CAPACITY, 20)}

    class Pool:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def apply(self, fn, args):
            seed = list(args[0])
            seed[0] = 0 if seed[0] else 1
            return seed, 100, "OPTIMAL"

    class Context:
        def Pool(self, *args):
            return Pool()

    monkeypatch.setattr(memory, "measure", fake_measure)
    monkeypatch.setattr(memory.multiprocessing, "get_context", lambda _: Context())
    seed = {"packet_groups": 12, "address_forms": {"123": "b"}}
    winner, _ = memory.search([["gather"] * 32 for _ in range(16)], seed, 1)
    assert seen[0]["address_forms"] == {"123": "b"}
    assert len(seen) == 2 and seen[1]["address_forms"] is None
    assert winner == seed
