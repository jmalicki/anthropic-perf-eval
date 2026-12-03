"""stage1_small: reduced base plans and the probe set at small shapes (no builds here)."""

from scripts.research import stage1_small as ss


def test_reduce_groups_clamps_counts_prefixes_and_sites():
    plan = {
        "rounds": 2,
        "groups": 32,
        "access": ["bits", {"gather": 2, "bits-flow": 30}],
        "packet_groups": 32,
        "pack_xor_prefix": [0, 32],
        "packet_strided_selects": [[1, 31, 2], [1, 0, 2]],
        "build_options": {"packet_groups": 32, "greedy_groups_in_flight": 32},
    }
    out = ss.reduce_groups(plan, 4)
    assert out["access"] == ["bits", {"gather": 2, "bits-flow": 2}]
    assert out["packet_groups"] == 4 and out["pack_xor_prefix"] == [0, 4]
    assert out["packet_strided_selects"] == [[1, 0, 2]]
    assert out["build_options"] == {"packet_groups": 4, "greedy_groups_in_flight": 4}
    assert plan["packet_groups"] == 32  # the input is not modified


def test_sites_and_probes_follow_the_shape(monkeypatch):
    # Sites need a shallow packet visit (>= 5 rounds for R4, 16 for R15) and packets (batch 256).
    for shape in ss.SHAPES:
        assert ss.shape_sites(shape) == []
        assert not any(k.startswith("site:") or k == "check:all-sites" for k in ss.probe_set(shape))
    monkeypatch.setitem(ss.SHAPES, "r16-b256", {"rounds": 16, "batch": 256, "height": 10})
    assert ss.shape_sites("r16-b256") == [(r, g) for r in (4, 15) for g in range(32)]
    probes = ss.probe_set("r16-b256")
    assert probes["site:15"] == (["CF"], [(15, 0)]) and len(probes["check:all-sites"][1]) == 64


def test_shape_plans_have_the_shape():
    for shape, s in ss.SHAPES.items():
        plan = ss.shape_plan(shape)
        assert plan["rounds"] == s["rounds"] == len(plan["access"])
        assert plan["groups"] == s["batch"] // 8
        assert plan["build_options"]["batch_size"] == s["batch"]
        assert plan["build_options"]["execution_contract"] == "graded"


def test_small_batch_shapes_use_the_packet_free_base():
    for shape, s in ss.SHAPES.items():
        plan = ss.shape_plan(shape)
        if s["batch"] >= ss.PACKET_MIN_BATCH:
            assert "stage1_base" not in plan  # the reduced 902 plan (round reduction may drop packets)
            continue
        assert ss.shape_sites(shape) == []
        for p in (plan, plan["build_options"]):
            assert p["packet_groups"] == 0 and not any(p["shallow_packet_groups"])
            assert not set(p["transform"]) & set(ss.PACKET_TRANSFORMS)
            assert p["pack_xor_prefix"] is None and p["packet_address_reuse_prefix"] is None
        assert "coalesce-loads" in plan["transform"]
        assert "packet-free" in plan["stage1_base"]
