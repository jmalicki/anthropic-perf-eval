"""Exercise a pinned address choice with an actual per-tick VALU conflict."""

import pytest

from scripts.search_address_forms import check_projection, solve_projection


def instance():
    baseline = [
        {"id": 1, "engine": "valu", "preds": [0]},
        {"id": 2, "engine": "valu", "preds": [1]},
    ]
    alternative = [
        {"id": "prefix", "engine": "flow", "preds": [0]},
        {"id": "address", "engine": "valu", "preds": ["prefix"]},
    ]
    return {
        "sites": {2: ({1, 2}, {"a": (baseline, 2), "b": (alternative, "address")}, 2)},
        "ready": {0: 1},
        "source_times": {1: 1, 2: 2},
        "outside": {("valu", 1): 5, ("valu", 2): 5},
    }


def test_pinned_choices_measure_valu_cost_after_feasibility():
    projection = instance()
    result = solve_projection(projection, "valu", 2)
    assert result["status"] == "OPTIMAL"
    assert result["choices"] == {2: "b"}


def test_pressure_check_rejects_slot_and_operand_violations():
    projection = instance()
    with pytest.raises(ValueError, match="unavailable"):
        check_projection(projection, {2: ("b", {"prefix": 1, "address": 1})})
    projection["outside"][("valu", 2)] = 6
    with pytest.raises(ValueError, match="capacity"):
        check_projection(projection, {2: ("b", {"prefix": 1, "address": 2})})
