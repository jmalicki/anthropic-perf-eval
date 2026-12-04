import pytest

from scripts.research.priced_uniform_lanes import choose
from scripts.research.retiming_price_certificate import Certificate, Price


def example():
    busy = [["+", 100 + i, 0, 0] for i in range(8)]
    return {
        "forest_height": 3,
        "batch_size": 8,
        "rounds": 3,
        "instrs": [
            {"load": [["const", 10, 4]]},
            {"alu": busy},
            {"alu": busy},
            {"valu": [["vbroadcast", 32, 10]]},
            {"store": [["vstore", 0, 32]]},
        ],
    }


def test_eight_lanes_can_use_two_partially_free_clocks():
    source = example()
    cert = Certificate(5, 5, 4, (Price("arithmetic lanes", 3, 4),), True)
    output, report = choose(source, cert, 1)
    assert report["saved_price"] == 8
    assert [t for _, t, _ in report["lanes"]] == [1] * 4 + [2] * 4
    assert [len(b.get("alu", ())) for b in output["instrs"][1:3]] == [12, 12]
    assert source["instrs"][3]["valu"] == [["vbroadcast", 32, 10]]


def test_zero_price_keeps_original_tape():
    source = example()
    output, report = choose(source, Certificate(5, 5, 4, (), False), 1)
    assert output == source and "lanes" not in report


def test_forbidden_shape_and_projection_fail_closed():
    source = example()
    with pytest.raises(ValueError, match="resource"):
        choose(source, Certificate(5, 5, 4, (Price("arithmetic lanes", 1, 4),), False), 1)
    del source["rounds"]
    with pytest.raises(ValueError, match="rounds"):
        choose(source, Certificate(5, 5, 4, (), True), 1)


def test_an_unexecuted_tick_cannot_host_new_scalar_lanes():
    source = example()
    source["instrs"][1] = {}
    output, _ = choose(source, Certificate(5, 5, 4, (Price("arithmetic lanes", 3, 4),), True), 1)
    assert [bool(b) for b in output["instrs"]] == [True, False, True, True, True]
