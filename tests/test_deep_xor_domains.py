from scripts.research.deep_xor_domains import Boundary, prove, replay, select


def test_shared_preparation_and_exact_raw_ports():
    boundaries = [Boundary(9, 256), Boundary(10, 256)]
    assert select(boundaries)["resources"] == (512, 512, 0, 0)
    prepared = select(boundaries, require_providers={9: {"in-place"}, 10: {"in-place"}})
    assert prepared["resources"] == (3072, 1280, 384, 32)
    assert select([Boundary(9, 256, exact_true_port=True)],
                  require_providers={9: {"in-place"}})["status"] == "INFEASIBLE"
    assert select([Boundary(9, 256), Boundary(10, 256, retained_normalization=True)])[
        "resources"] == (256, 512, 0, 0)


def test_lazy_arm_swap_and_d10_lane_one():
    solution = select([Boundary(9, 8, preencoded_input=True),
                       Boundary(10, 8, preencoded_input=True)])
    selected = [next(iter(group)) for group in solution["plan"]]
    assert solution["resources"] == (0, 16, 0, 1)
    assert len(replay(8, selected, 16, warm_levels=(9, 10))["paths"]) == 4
    assert prove()["single_slot_raw_join_forms_excluded"] == 50
