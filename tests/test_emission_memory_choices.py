import multiprocessing

from scripts import emission_memory_choices as memory
from scripts.emission_tree_prefixes import CAPACITY, propose
from solver.emission_plan import expand_plan, plan_document


def test_memory_solver_combines_modes_and_obeys_index_buffer():
    choices = memory.MemoryChoices(32, 2, memory.REWRITES + memory.TERMINALS, True)
    opts = {"packet_groups": 4, "raw_root_groups": 6, "shallow_packet_groups": [0, 1],
            "packet_levels": 3, "packet_layout": "packed", "packet_third_level_groups": 3,
            "transform": ["early-branch-bit", "memory-forward", "fused-load-window", "pure-cse",
                          "route-lanes-bank-one"]}
    seed = choices.encode(opts)
    assert choices.decode(seed) == opts
    history = [{"point": list(seed), "simulator_cycles": 100,
                "demand": dict.fromkeys(CAPACITY, 20)}]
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
    doc = plan_document(rows, 10, packet_levels=3, transform=["memory-forward"],
                        build_options={"packet_levels": 2, "transform": ["fused-load-window"]})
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
        return {"simulator_cycles": 95 if deep == 2 and transforms else 100,
                "demand": dict.fromkeys(CAPACITY, 20)}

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
    monkeypatch.setattr(kernel_build_args, "EMISSION_DEFAULTS",
                        {"transform": None, memory.EARLY_GROUPS: None})
    rows = [["gather"] * 32 for _ in range(16)]

    def measure(_, opts, deep):
        requested = opts.get(memory.EARLY_GROUPS) or [0] * 16
        applied = [(r, g) for r in (7, 8, 9) for g in range(requested[r])]
        return {"simulator_cycles": 91 if applied else 100, "demand": dict.fromkeys(CAPACITY, 20),
                "early_branch_bit_sites": applied}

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
    assert memory.seed_memory_options(doc, kernel_build_args.EMISSION_DEFAULTS,
                                      kernel_build_args.TRANSFORM_RULES) == {
        "transform": [memory.EARLY_RULE], memory.EARLY_GROUPS: prefixes}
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
        return {"simulator_cycles": 951 if improved else 953,
                "demand": dict.fromkeys(CAPACITY, 20)}

    monkeypatch.setattr(memory, "measure", measure)
    winner, trace = memory.search(rows, {"packet_groups": 20, "raw_root_groups": 17}, 4, ("root",))
    assert winner["transform"] == ["coalesce-loads"]
    assert trace["best_cycles"] == 951
    assert [sample["build_options"]["transform"] for sample in trace["proposals"][1:4]] == [
        [rule] for rule in rules[:3]]
    assert all(p["origin"] == "cp_sat_calibration" and p["build_options"]["raw_root_groups"] == 17
               for p in trace["proposals"][1:4])
    assert len(trace["proposals"]) == 5


def test_cp_sat_tunes_a_reported_route_slot_and_persists_it(monkeypatch):
    import kernel_build_args

    bank = "route-lanes-bank-one"
    monkeypatch.setattr(kernel_build_args, "TRANSFORM_RULES", [bank])
    monkeypatch.setattr(kernel_build_args, "EMISSION_DEFAULTS",
                        {"transform": None, memory.ROUTE_SITE: None})
    rows = [["gather"] * 32 for _ in range(16)]

    def measure(_, opts, deep):
        if opts.get("transform") != [bank]:
            assert opts.get(memory.ROUTE_SITE) is None
            return {"simulator_cycles": 953, "demand": dict.fromkeys(CAPACITY, 20)}
        site = opts.get(memory.ROUTE_SITE) or 0
        assert (deep, opts.get("raw_root_groups", 0)) == (9, 3)
        assert site in (0, 83)
        return {"simulator_cycles": 951 if site == 83 else 952,
                "demand": dict.fromkeys(CAPACITY, 20), "route_lane_sites": [0, 83],
                "route_lane_selected": site}

    monkeypatch.setattr(memory, "measure", measure)
    winner, trace = memory.search(rows, {"packet_groups": 9, "raw_root_groups": 3}, 2)
    assert winner[memory.ROUTE_SITE] == 83 and trace["best_cycles"] == 951
    assert [p["origin"] for p in trace["proposals"]] == ["seed", "cp_sat_calibration", "cp_sat_route_site"]
    doc = plan_document(rows, 10, **winner)
    assert memory.seed_memory_options(doc, kernel_build_args.EMISSION_DEFAULTS,
                                      kernel_build_args.TRANSFORM_RULES) == {
        "transform": [bank], memory.ROUTE_SITE: 83}
    replay, replay_trace = memory.search(rows, winner, 0)
    assert replay == winner and replay_trace["seed_cycles"] == 951


def test_cp_sat_selects_expression_classes_and_roundtrips_mask(monkeypatch):
    import kernel_build_args

    monkeypatch.setattr(kernel_build_args, "TRANSFORM_RULES", [memory.CSE_RULE])
    monkeypatch.setattr(kernel_build_args, "EMISSION_DEFAULTS",
                        {"transform": None, memory.CSE_CLASSES: None, memory.CSE_SIGNATURE: None})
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
        return score | {"simulator_cycles": cycles, "pure_cse_selected": selection,
                        "pure_cse_signature": signature, "pure_cse_candidates": [(7, 4, 1, 3), (40, 1, 8, 100)]}

    monkeypatch.setattr(memory, "measure", measure)
    winner, trace = memory.search(rows, {"packet_groups": 12}, 2)
    assert winner[memory.CSE_CLASSES] == [7] and trace["best_cycles"] == 90
    assert [p["origin"] for p in trace["proposals"]] == ["seed", "cp_sat_calibration", "cp_sat_cse_classes"]
    assert trace["proposals"][-1]["predicted_cycles"] > 90
    doc = plan_document(rows, 10, **winner)
    assert memory.seed_memory_options(doc, kernel_build_args.EMISSION_DEFAULTS,
                                      kernel_build_args.TRANSFORM_RULES) == {
        "transform": [memory.CSE_RULE], memory.CSE_CLASSES: [7], memory.CSE_SIGNATURE: signature}
    replay, replay_trace = memory.search(rows, winner, 0)
    assert replay == winner and replay_trace["seed_cycles"] == 90


def test_cse_discovery_falls_back_to_no_share_when_sharing_all_exceeds_scratch(monkeypatch):
    import kernel_build_args

    monkeypatch.setattr(kernel_build_args, "TRANSFORM_RULES", [memory.CSE_RULE])
    monkeypatch.setattr(kernel_build_args, "EMISSION_DEFAULTS",
                        {"transform": None, memory.CSE_CLASSES: None, memory.CSE_SIGNATURE: None})
    rows = [["gather"] * 32 for _ in range(16)]

    def measure(_, opts, deep):
        score = {"simulator_cycles": 100, "demand": dict.fromkeys(CAPACITY, 20)}
        if opts.get("transform") != [memory.CSE_RULE]:
            return score
        selection = opts.get(memory.CSE_CLASSES)
        if selection is None:
            return {"scratch_exceeded": True}
        return score | {"simulator_cycles": 99 if selection else 100, "pure_cse_selected": selection,
                        "pure_cse_signature": "same", "pure_cse_candidates": [(0, 1, 1, 2), (1, 1, 1, 2)]}

    monkeypatch.setattr(memory, "measure", measure)
    winner, trace = memory.search(rows, {}, 3)
    assert len(winner[memory.CSE_CLASSES]) == 1
    assert trace["best_cycles"] == 99
    assert [p["origin"] for p in trace["proposals"]] == [
        "seed", "cp_sat_calibration", "cse_discovery", "cp_sat_cse_classes"]


def test_cse_exploration_uses_distinct_mask_cardinalities():
    entries = [(i, 1, 1, i + 1) for i in range(8)]
    history = [{"point": [1], "simulator_cycles": 100, "build_options": {"transform": [memory.CSE_RULE]},
                "pure_cse_signature": "exact", "pure_cse_candidates": entries,
                "pure_cse_selected": list(range(8))}]
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        for strategy, count in (("balanced", 4), ("sparse", 2), ("dense", 6)):
            _, opts, _, status = pool.apply(memory.propose_cse, (history, strategy))
            assert len(opts[memory.CSE_CLASSES]) == count and status in ("OPTIMAL", "FEASIBLE")
            assert opts[memory.CSE_SIGNATURE] == "exact"
