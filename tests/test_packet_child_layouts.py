from itertools import permutations, product

from solver.count_bounds.child_arm_layouts import retained_packet_order


def test_retained_fields_against_all_write_orders():
    for fields in product(((0,), (1,), (2,), (0, 1), (1, 2)), repeat=3):
        starts = [0, 1, 3]

        def holds(order):
            words = {}
            for i in order:
                for x in range(starts[i], starts[i] + 3):
                    words[x] = i
            return all(words[starts[i] + field] == i for i, row in enumerate(fields) for field in row)

        witness = retained_packet_order(starts, fields, 3)
        assert (witness is not None) == any(holds(p) for p in permutations(range(3)))
        if witness is not None:
            assert holds(witness)


def test_two_parity_chains_require_compatible_record_fields():
    starts = [0, 2, 4, 6]
    assert retained_packet_order(starts, [(0, 1)] * 4, 8) == (0, 1, 2, 3)
    assert retained_packet_order(starts, [(1, 2)] * 4, 8) is None
    for field in (1, 2):
        assert retained_packet_order(range(8), [(field,)] * 8, 8) is None
    assert retained_packet_order(range(8), [(0,)] * 8, 8) == tuple(range(8))


def test_typed_arm_covers_preserve_incumbent_and_masks():
    from solver.count_bounds.child_arm_layouts import PacketChild, materialize, project
    from solver.count_bounds.providers import Work

    site = PacketChild(3, 1, 245, 90, tuple(range(8)), tuple(range(10, 18)), (1, 2), tuple(range(100, 116)))
    problem, recipes = project([site])
    assert materialize(problem, recipes, problem.baseline) == {"child_arm_banks": []}
    import pytest

    with pytest.raises(ValueError, match="disjoint"):
        project([site, site])
    costs = {recipes[p.id][2]: p.work for p in problem.providers}
    assert costs == {
        0: Work(alu=16),
        1: Work(alu=8, valu=1, load=1, store=8),
        2: Work(alu=8, valu=1, load=1, store=8),
        3: Work(valu=1, load=2, store=16),
    }
    for p in problem.providers[1:]:
        assert materialize(problem, recipes, (p.id,)) == {"child_arm_banks": [recipes[p.id]]}


def test_public_projection_rejects_a_second_reader_of_an_arm():
    from solver.count_bounds.child_arm_layouts import discover

    def op(i, engine, name, dest, *arguments):
        return {
            "id": i,
            "engine": engine,
            "opcode": name,
            "dest": dest,
            "srcs": [{"VReg": {"id": v}} for v in arguments],
        }

    ops, groups = [], {}
    for lane in range(8):
        packet = 1000 + lane
        fields = list(range(100 + 8 * lane, 108 + 8 * lane))
        groups[str(packet)] = fields
        ops.append(op(lane, "load", "vload", f"v{packet}_v", 7000 + lane))
        for arm in (0, 1):
            dst = 2000 + 8 * arm + lane
            ops.append(op(dst, "alu", "^", f"v{dst}_s", 4000 + lane, fields[arm + 1]))
    for arm in (0, 1):
        groups[str(5000 + arm)] = list(range(2000 + 8 * arm, 2008 + 8 * arm))
    choose = op(6000, "flow", "vselect", "v6000_v", 99, 5000, 5001)
    choose["region"] = {"round": 2, "group": 1, "kind": "node_xor"}
    graph = {"ssa_ops": ops + [choose], "vector_group_lanes": groups}
    assert len(discover(graph)) == 1
    extra = op(7001, "alu", "^", "v7001_s", 2000, 7)
    graph["ssa_ops"].append(extra)
    assert not discover(graph)
    extra["srcs"] = []
    extra["dep_ids"] = [2000]
    assert not discover(graph)


def test_measurement_preserves_scalar_cycles_and_sample_evidence(monkeypatch):
    from scripts.research import check_packet_child_arms as study

    samples = [{"layout": "frozen", "seed": 1, "cycles": 12}]
    monkeypatch.setattr(
        study,
        "simulator_check",
        lambda _: {"cycles": 12, "score_kind": "sampled_frozen_max_not_proven_worst", "samples": samples},
    )
    assert study.measurement_report([], 10, {"ops": [{"engine": "alu"}]}) == {
        "cycles": 12,
        "peak": 10,
        "score_kind": "sampled_frozen_max_not_proven_worst",
        "samples": samples,
        "slots": {"alu": 1},
    }
