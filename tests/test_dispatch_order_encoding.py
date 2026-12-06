from itertools import product

import pytest

from solver.control_dispatch.boundary import BoundaryArm, check
from solver.control_dispatch.order_encoding import decide_slots
from solver.control_dispatch.schedule import IssueGraph


@pytest.mark.parametrize("horizon", [2, 3, 4, 5])
def test_horizon_matches_exhaustive_source_calendars(horizon):
    graph = IssueGraph(
        demands=((("alu", 2),), (("alu", 1), ("flow", 1)), (("alu", 1),), (("flow", 1),)),
        edges=((0, 1, 1), (1, 0, -1), (2, 1, 0), (1, 3, 1)),
        latest=((3, 3),),
    )
    arm = BoundaryArm("test", ("a", "b", "c", "d"), graph, (0, 0, 1, 0), (1, 1, 2, 1), (0, 1, 1, 2))
    capacities = {"alu": 2, "flow": 1}
    valid = set()
    for clocks in product(range(horizon), repeat=4):
        try:
            check(arm, clocks, horizon, capacities)
        except ValueError:
            continue
        valid.add(clocks)
    result, witness = decide_slots(arm, capacities, horizon=horizon, budget=1)
    if valid:
        assert result["status"] == "OPTIMAL" and tuple(witness) in valid
    else:
        assert result["status"] == "INFEASIBLE" and witness is None
