from scripts.research.two_region_budget import budget_cover, combine
from solver.count_bounds.providers import Port


def test_two_region_cover_counts_shared_setup_once_and_respects_all_paths():
    deep = Port("deep", "prehash")
    r14 = Port("r14", "prehash")
    r15 = Port("r15", "prehash")
    covers = {"deep": (deep,), "keep14": (r14,), "keep15": (r15,), "packed": (r14, r15)}
    common = {
        "exterior": combine({}),
        "deep": combine({"load": 2}),
        "keep14": combine({"load": 3}),
        "keep15": combine({"load": 3}),
        "packed": combine({"load": 1}),
    }
    paths = {
        "first": common | {"shared": combine({"load": 2})},
        "second": common | {"shared": combine({"load": 3})},
    }
    setups = {"shared": ("deep", "packed")}
    result = budget_cover(covers, paths, setups, pooled=False, target=3)
    assert result["cover"] == ["deep", "packed"]
    assert result["per_path"]["first"]["load"] == 5
    assert result["per_path"]["second"]["load"] == 6
    assert result["cycle_count_floor"] == 3

    native = budget_cover(covers, paths, setups, required=("keep14",), pooled=False, target=3)
    assert native["cover"] == ["deep", "keep14", "keep15"]
    assert native["per_path"]["second"]["load"] == 11
    assert native["at_target"] == "count-infeasible"
