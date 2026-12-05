"""Exhaustively check small schedules, including simultaneous old-value reads."""

import os
import subprocess
import sys
import unittest
from itertools import product
from pathlib import Path
from types import SimpleNamespace

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.path.insert(
        0, str(Path(__file__).resolve().parents[1] / "docs/research/ssa-gather-fields")
    )
    from alias_retime import audit_graph, memory_edges


def test_isolated_memory_order():
    result = subprocess.run(
        [sys.executable, __file__],
        check=False,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


class MemoryOrderTest(unittest.TestCase):
    __test__ = False  # pytest runs these only in the isolated child.

    def test_all_small_schedules_and_possible_addresses(self):
        # Store A; a possibly aliased load; independent store B; load A.
        ops = [SimpleNamespace(cycle=t) for t in range(4)]
        trace = {0: (set(), {0}), 1: ({0, 1}, set()), 2: (set(), {1}), 3: ({0}, set())}
        edges = memory_edges(ops, [trace])
        self.assertNotIn((0, 2), edges)  # Distinct stores may cross.
        self.assertEqual(edges[1, 2], 0)  # A read may coissue with a later write.
        for address in (0, 1):

            def run(ticks, address=address):
                mem, seen = [3, 5], {}
                for t in sorted(set(ticks)):
                    if ticks[1] == t:
                        seen[1] = mem[address]
                    if ticks[3] == t:
                        seen[3] = mem[0]
                    if ticks[0] == t:
                        mem[0] = 7
                    if ticks[2] == t:
                        mem[1] = 11
                return mem, seen

            expected = run((0, 1, 2, 3))
            for times in product(range(4), repeat=4):
                if all(times[b] >= times[a] + lag for (a, b), lag in edges.items()):
                    self.assertEqual(run(times), expected, (address, times))

    def test_overlapping_simultaneous_writes_stay_together(self):
        ops = [SimpleNamespace(cycle=0), SimpleNamespace(cycle=0)]
        self.assertEqual(
            memory_edges(ops, [{0: (set(), {0}), 1: (set(), {0})}]),
            {(0, 1): 0, (1, 0): 0},
        )

    def test_audit_rejects_missing_access_and_solver_edge(self):
        ops = [
            SimpleNamespace(index=0, cycle=0, engine="load", slot=["load"]),
            SimpleNamespace(index=1, cycle=1, engine="store", slot=["store"]),
        ]
        trace = {0: ({1}, set()), 1: (set(), {1})}
        graph = SimpleNamespace(ops=ops, memory={(0, 1): 0}, edges={(0, 1): 0})
        audit_graph(graph, [trace, trace])
        with self.assertRaises(ValueError):
            audit_graph(graph, [{0: trace[0]}, trace])
        graph.edges.clear()
        with self.assertRaises(ValueError):
            audit_graph(graph, [trace, trace])


if __name__ == "__main__":
    unittest.main()
