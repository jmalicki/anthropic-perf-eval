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
            return all(words[starts[i] + field] == i
                       for i, row in enumerate(fields) for field in row)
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

    site = PacketChild(3, 1, 245, 90, tuple(range(8)), tuple(range(10, 18)), (1, 2))
    problem, recipes = project([site])
    assert materialize(problem, recipes, problem.baseline) == {"child_arm_banks": []}
    costs = {recipes[p.id][2]: p.work for p in problem.providers}
    assert costs == {0: Work(alu=16), 1: Work(alu=8, valu=1, load=1, store=8),
                    2: Work(alu=8, valu=1, load=1, store=8), 3: Work(valu=1, load=2, store=16)}
    for p in problem.providers[1:]:
        assert materialize(problem, recipes, (p.id,)) == {"child_arm_banks": [recipes[p.id]]}
