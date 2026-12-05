"""Exhaustively check small schedules, including simultaneous old-value reads."""

import unittest
from itertools import product
from types import SimpleNamespace

from alias_retime import memory_edges


class MemoryOrderTest(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
