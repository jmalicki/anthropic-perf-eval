"""Check timing after replacing multi-output instructions with independent words."""

import pytest

from solver.live_work import project_word_dependencies


def test_projected_paths_distinguish_lanes():
    order = ("a", "b", "pair", "result", "store")
    outputs = dict(a={0}, b={1}, pair={2, 3}, result={4}, store=set())
    a, b = ("a", 0), ("b", 1)
    inputs = dict(a=[], b=[], pair=[a, b], result=[("pair", 2)], store=[("result", 4)])
    ports = {"pair": {2: [a], 3: [b]}, "result": {4: [a]}}
    assert project_word_dependencies(order, inputs, outputs, ports)["store"] == {"a"}
    assert project_word_dependencies(order, inputs, outputs, {})["store"] == {"result"}
    ports["result"][4] = [b]
    with pytest.raises(ValueError, match="after earlier ports are contracted"):
        project_word_dependencies(order, inputs, outputs, ports)


def test_granted_output_without_inputs_is_free():
    order = (0, 1, 2)
    outputs = {0: {10}, 1: {12}, 2: set()}
    inputs = {0: [], 1: [(0, 10)], 2: [(1, 12)]}
    assert project_word_dependencies(order, inputs, outputs, {1: {}}) == {0: set(), 2: set()}
    with pytest.raises(ValueError, match="unknown output"):
        project_word_dependencies(order, inputs, outputs, {1: {13: []}})
    with pytest.raises(ValueError, match="unavailable version"):
        project_word_dependencies(order, inputs, outputs, {1: {12: [(0, 11)]}})
    with pytest.raises(ValueError, match="no earlier word version"):
        project_word_dependencies((1, 0, 2), inputs, outputs, {})
