from copy import deepcopy

import pytest

from scripts.research.verify_hash_tail_calendar import exact, laws


def test_adjusted_state_bit_and_observable_frame():
    laws()
    # Two unconstrained input words, then an observable store of state and bit.
    setup = [
        {"load": [["load", 1, 0], ["load", 2, 0]]},
        {"load": [["const", 3, 9], ["const", 4, 1]]},
    ]
    reference = {
        "instrs": setup
        + [
            {"alu": [["^", 5, 1, 2]]},
            {"alu": [["^", 6, 5, 3], ["&", 7, 5, 4]]},
            {"flow": [["select", 8, 7, 0, 4]]},
            {"store": [["store", 0, 6], ["store", 0, 8]]},
        ]
    }
    transformed = {
        "instrs": setup
        + [
            {"alu": [["^", 5, 1, 3]]},
            {"alu": [["^", 6, 5, 2]]},
            {"alu": [["&", 8, 6, 4]]},
            {"store": [["store", 0, 6], ["store", 0, 8]]},
        ]
    }
    assert exact(reference, transformed, 7) == [2, 2]
    damaged = deepcopy(transformed)
    damaged["instrs"][-2]["alu"][0][2] = 5
    with pytest.raises(ValueError, match="different memory events"):
        exact(reference, damaged, 7)


def test_rejects_changed_load_and_control():
    ref = {"instrs": [{"load": [["const", 1, 4]]}, {"load": [["load", 3, 1]]}]}
    changed = deepcopy(ref)
    changed["instrs"][1]["load"][0][2] = 0
    with pytest.raises(ValueError, match="different memory events"):
        exact(ref, changed, 8)
    changed = deepcopy(ref)
    changed["instrs"][0]["flow"] = [["halt"]]
    with pytest.raises(ValueError, match="observable control"):
        exact(ref, changed, 8)
