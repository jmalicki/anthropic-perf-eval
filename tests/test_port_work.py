"""Exhaustively check nested paths and block substitution on a separate small graph."""

from itertools import product
import os
from pathlib import Path
import subprocess
import sys


def exercise():
    from solver.port_work import live_work, minimum_changes, minimum_resource_patterns, project

    # Two stores share a costly producer; each store can bypass part of the
    # chain. A further route to producer 0 survives until both switches change.
    parents = {0: set(), 1: {0}, 2: {0}, 3: {1, 2}, 4: {1}, 5: {3, 4}, 6: {2}}
    roots = {5, 6}
    groups = {(5, 3): 0, (3, 1): 1, (5, 4): 2, (3, 2): 3, (6, 2): 3}
    weights = [{i: w for i, w in enumerate(ws)} for ws in ([9, 3, 2, 1, 5, 0, 0], [0, 0, 5, 5, 0, 0, 0])]
    projections = [project(parents, roots, groups, w) for w in weights]
    oracle = []
    for flags in product((0, 1), repeat=4):
        changed = {i for i, bit in enumerate(flags) if bit}
        mask = sum(1 << i for i in changed)
        actual = [live_work(parents, roots, groups, w, changed) for w in weights]
        for observed, costs in zip(actual, projections, strict=True):
            assert observed == sum(w for terms, w in costs.items() if any(not (m & mask) for m in terms))
        oracle.append((changed, actual))
    for capacity in (0, 5, 10, 16, 20):
        for limits, fees in (((capacity,), (0,)), ((capacity, 9), (1, 1))):
            possible = [
                s
                for s, costs in oracle
                if all(
                    w + len(s) * fee <= limit for w, fee, limit in zip(costs[: len(limits)], fees, limits, strict=True)
                )
            ]
            resources = list(zip(projections[: len(limits)], limits, fees, strict=True))
            results = [minimum_resource_patterns(resources, 4, 1)]
            if len(limits) == 1:
                results.append(minimum_changes(projections[0], 4, capacity, 1))
            for r in results:
                if possible:
                    assert r["status"] == "OPTIMAL"
                    assert set(r["changed"]) in possible
                    assert len(r["changed"]) == min(map(len, possible)) == r["bound"]
                else:
                    assert r["status"] == "INFEASIBLE"
    # Interpret arbitrary DNF presentations identically in both formulations.
    for solve in (minimum_changes, lambda c, n, cap, b: minimum_resource_patterns([(c, cap, 0)], n, b)):
        assert solve({(0, 1): 5}, 1, 0, 1)["status"] == "INFEASIBLE"
        assert solve({(): 9, (1, 3, 1): 2, (1,): 2}, 2, 3, 1)["changed"] == [0]
        for invalid in ({(1,): -1}, {(-1,): 1}, {(4,): 1}, {(True,): 1}):
            try:
                solve(invalid, 2, 0, 1)
            except ValueError:
                continue
            raise AssertionError("accepted invalid issue cost or mask")

    # Two interchangeable blocks each require the same global producer.
    # Paying its five units twice would incorrectly force a replacement.
    shared = {(1, 2): 5, (1,): 4, (2,): 4}
    for cap, best in ((13, 0), (9, 1), (4, 2)):
        result = minimum_resource_patterns([(shared, cap, 0)], 2, 1, max_width=1)
        assert result["families"] == 1 and result["shared"] == 1
        assert result["status"] == "OPTIMAL" and len(result["changed"]) == best


def test_port_work():
    # Keep OR-Tools in a separate process from the native scheduler extension.
    root = str(Path(__file__).resolve().parents[1])
    subprocess.run([sys.executable, __file__], check=True, env={**os.environ, "PYTHONPATH": root})


if __name__ == "__main__":
    exercise()
