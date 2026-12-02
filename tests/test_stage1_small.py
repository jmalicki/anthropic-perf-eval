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


def test_sites_and_probes_follow_the_shape():
    assert ss.shape_sites("r4-b64") == []
    assert ss.shape_sites("r16-b32") == [(r, g) for r in (4, 15) for g in range(4)]
    assert "site:4" not in ss.probe_set("r4-b64") and "check:all-sites" not in ss.probe_set("r4-b64")
    probes = ss.probe_set("r16-b32")
    assert probes["site:15"] == (["CF"], [(15, 0)]) and len(probes["check:all-sites"][1]) == 8


def test_shape_plans_have_the_shape():
    for shape, s in ss.SHAPES.items():
        plan = ss.shape_plan(shape)
        assert plan["rounds"] == s["rounds"] == len(plan["access"])
        assert plan["groups"] == s["batch"] // 8
        assert plan["build_options"]["batch_size"] == s["batch"]


def test_small_batch_shapes_are_refused_for_the_902_base():
    import pytest

    for shape, s in ss.SHAPES.items():
        if s["batch"] < ss.BASE_PLAN_MIN_BATCH:
            with pytest.raises(SystemExit, match="packet-free base plan"):
                ss.check_shape(shape)
        else:
            ss.check_shape(shape)
