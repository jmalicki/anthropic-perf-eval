"""A replacement cannot charge a word erased by an earlier selected replacement."""

from importlib import import_module

import pytest


def test_projected_paths_distinguish_lanes():
    check = import_module("docs.research.parallel-mux-service.pointer_inputs").check_original_paths
    a, b, pair, result = [(i, "alu", 0) for i in range(4)]

    class Graph:
        effects = {a: ({0}, set()), b: ({1}, set()), pair: ({2, 3}, {0, 1}), result: ({4}, {2})}

        def reaches(self, word, tick):
            return {0: a, 1: b, 2: pair}[word]

    ports = {(pair, 2): {(a, 0)}, (pair, 3): {(b, 1)}, (result, 4): {(a, 0)}}
    check(Graph(), {pair, result}, ports)
    ports[result, 4] = {(b, 1)}
    with pytest.raises(ValueError, match="after other ports are contracted"):
        check(Graph(), {pair, result}, ports)
