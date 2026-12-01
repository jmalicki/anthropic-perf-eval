from itertools import product

from scripts.research.child_layout_frontier import Counts, floor, projection


def test_port_projection_agrees_with_all_assignments_including_dual_arms():
    capacity = Counts(6, 2, 2, 1)
    groups, width = 3, 2
    for alu, loads, stores, flow in product((15, 19, 23), (2, 4, 7), (1, 5, 7), (0, 2, 4)):
        work = Counts(alu, loads, stores, flow)

        def fits(horizon):
            for form in product(range(4), repeat=groups):
                changed = groups - form.count(0)
                demand = (
                    alu - width * changed,
                    loads + form.count(2) + 2 * form.count(3),
                    stores + width * (form.count(2) + 2 * form.count(3)),
                    flow + form.count(1),
                )
                if all(d <= horizon * c for d, c in zip(demand, vars(capacity).values())):
                    return True
            return False

        first = next(h for h in range(12) if fits(h))
        assert floor(work, capacity, groups, width) == first
        for h in range(1, 6):
            assert projection(work, capacity, groups, width, h)["feasible"] == fits(h)
