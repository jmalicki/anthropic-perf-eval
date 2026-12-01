from scripts.research.native_dispatch_bound import optimistic_capacity


def test_partial_dispatch_bound_keeps_zero_and_all_thirteen_groups():
    assert optimistic_capacity(860)["max_groups"] == 13
    assert optimistic_capacity(850)["max_groups"] == 3
    assert optimistic_capacity(846)["max_groups"] == 0
    assert optimistic_capacity(845)["status"] == "INFEASIBLE"
