"""Exercise a pinned address choice with an actual per-tick VALU conflict."""

import multiprocessing

import pytest

from scripts import search_address_forms
from scripts.search_address_forms import check_projection, lift_setup_witness, solve_projection


def solve(projection, objective):
    # The production CLI isolates CP-SAT from the native compiler as well.
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        return pool.apply(solve_projection, (projection, objective, 2))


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
    result = solve(projection, "valu")
    assert result["status"] == "OPTIMAL"
    assert result["choices"] == {2: "b"}


def test_pressure_check_rejects_slot_and_operand_violations():
    projection = instance()
    with pytest.raises(ValueError, match="unavailable"):
        check_projection(projection, {2: ("b", {"prefix": 1, "address": 1})})
    projection["outside"][("valu", 2)] = 6
    with pytest.raises(ValueError, match="capacity"):
        check_projection(projection, {2: ("b", {"prefix": 1, "address": 2})})


def test_joint_setup_uses_earlier_slot_when_alternative_adds_an_early_reader():
    projection = instance()
    projection["ready"][3] = 4
    projection["sites"][2][1]["b"][0][0]["preds"].append(3)
    assert solve(projection, "valu")["choices"] == {2: "a"}
    projection["setup"] = {3: ("valu", 0, 3)}
    assert solve(projection, "valu")["choices"] == {2: "b"}
    with pytest.raises(ValueError, match="unavailable"):
        check_projection(projection, {2: ("b", {"prefix": 1, "address": 2})}, {3: 1})
    check_projection(projection, {2: ("b", {"prefix": 1, "address": 2})}, {3: 0})


def test_released_consumer_has_its_own_boundary_deadline():
    projection = instance()
    cover, alternatives, deadline = projection["sites"][2]
    projection["sites"][2] = cover | {4}, alternatives, deadline
    projection["source_times"][4] = 3
    projection["deadlines"] = {2: {4: 4}}
    projection["pressure"] = {(2, 4): 2}
    projection["boundary_targets"] = {(2, 4): 3}
    for form, end in alternatives.values():
        form.append({"id": 4, "engine": "load", "preds": [end]})
    assert solve(projection, "feedback-valu")["choices"] == {2: "b"}
    check_projection(projection, {2: ("b", {"prefix": 1, "address": 2, 4: 4})})
    with pytest.raises(ValueError, match="unavailable"):
        check_projection(projection, {2: ("b", {"prefix": 1, "address": 2, 4: 5})})


def test_setup_witness_lifts_with_original_consumer_placement():
    projection = instance()
    cover, alternatives, deadline = projection["sites"][2]
    projection["sites"][2] = cover | {4}, alternatives, deadline
    projection["source_times"][4] = 3
    projection["deadlines"] = {2: {4: 4}}
    projection["setup"] = {}
    for form, end in alternatives.values():
        form.append({"id": 4, "engine": "load", "preds": [end]})
    placements, setup = lift_setup_witness(projection, ({2: ("b", {"prefix": 1, "address": 2})}, {}))
    assert placements == {2: ("b", {"prefix": 1, "address": 2, 4: 3})}
    assert setup == {}


def test_open_untagged_load_preserves_fixed_raw_and_war_edges(monkeypatch):
    projection = instance()
    projection["ready"].update({3: 4, 4: 5, 5: 6})
    projection["source_times"].update({3: 3, 4: 4, 5: 5})
    projection["outside"]["load", 4] = 1
    monkeypatch.setattr(search_address_forms, "project", lambda _: projection)
    load = {
        "id": 4,
        "engine": "load",
        "opcode": "vload",
        "cycle": 4,
        "dest": "v4_v",
        "dep_ids": [2],
        "mem_deps": [{"source": 3, "latency": 1}],
    }
    schedule = {
        "ops": [load],
        "ssa_ops": [
            {"id": 0, "opcode": "const", "dep_ids": [], "dest": "v0_s"},
            {"id": 3, "dep_ids": [], "dest": None},
            load,
            {"id": 5, "dep_ids": [], "dest": None, "mem_deps": [{"source": 4, "latency": 0}]},
        ],
    }
    feedback = {"ssa_ops": [load | {"cycle": 6}]}
    opened = search_address_forms.open_consumers(schedule, feedback)
    assert opened["pressure"] == {(2, 4): 3}
    assert opened["earliest_ticks"] == {2: {4: 4}}
    assert opened["deadlines"] == {2: {4: 5}}
    checked = solve(opened, "feedback-valu")
    assert checked["choices"] == {2: "b"}
    for illegal_tick in (3, 6):
        with pytest.raises(ValueError, match="unavailable"):
            check_projection(opened, {2: ("b", {"prefix": 1, "address": 2, 4: illegal_tick})})
    check_projection(opened, {2: ("b", {"prefix": 1, "address": 2, 4: 5})})
