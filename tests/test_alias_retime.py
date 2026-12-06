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
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "docs/research/ssa-gather-fields"))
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

    def test_stable_slot_order_with_partial_scalar_vector_overlap(self):
        from scripts.reschedule_kernel import emit
        from upstream.tests import frozen_problem
        import problem

        # The scalar store aliases lane 3 of the vector store. The first load
        # reads the old lane and the second observes the winner of the tie.
        slots = [
            ("load", ["load", 25, 1]),
            ("store", ["vstore", 0, 8]),
            ("store", ["store", 1, 2]),
            ("load", ["load", 26, 1]),
        ]
        trace = {
            3: ({3}, set()),
            2: (set(), {3}),
            1: (set(), set(range(8))),
            0: ({3}, set()),
        }
        for source_ticks in ((0, 1, 2, 3), (0, 1, 1, 2), (0, 0, 1, 2)):
            ops = [
                SimpleNamespace(index=i, cycle=t, engine=e, slot=slot)
                for i, (t, (e, slot)) in enumerate(zip(source_ticks, slots, strict=True))
            ]
            edges = memory_edges(ops, [trace], stable_store_slots=True)
            graph = SimpleNamespace(ops=ops, edges=edges, memory=edges)
            audit_graph(graph, [trace, trace], stable_store_slots=True)
            self.assertEqual(edges[1, 2], 0)
            self.assertNotIn((2, 1), edges)
            tied = False
            for times in product(range(3), repeat=4):
                if any(times[b] < times[a] + lag for (a, b), lag in edges.items()):
                    continue
                tape = emit(graph, times)
                tied |= times[1] == times[2]
                for abi in (problem, frozen_problem):
                    machine = abi.Machine([20] * 8, tape, abi.DebugInfo(scratch_map={}), n_cores=1)
                    words = machine.cores[0].scratch
                    words[0:3] = [0, 3, 99]
                    words[8:16] = list(range(8))
                    machine.run()
                    self.assertEqual((words[25], words[26]), (20, 99))
                    self.assertEqual(machine.mem, [0, 1, 2, 99, 4, 5, 6, 7])
            self.assertTrue(tied)

    def test_frontier_implies_strict_reads_across_possible_writes_on_two_layouts(self):
        from store_frontier import frontier_edges, verify_frontier

        engines = ["store", "load", "store", "store", "load"]
        ops = [
            SimpleNamespace(index=i, cycle=t, engine=e, slot=[e])
            for i, (t, e) in enumerate(zip((0, 1, 1, 1, 2), engines, strict=True))
        ]
        traces = [
            {0: (set(), {0}), 1: ({0}, set()), 2: (set(), {0, 1}), 3: (set(), {0}), 4: ({0}, set())},
            {0: (set(), {1}), 1: ({0}, set()), 2: (set(), {0}), 3: (set(), {0}), 4: ({1}, set())},
        ]
        dense = memory_edges(ops, traces, stable_store_slots=True)
        compact = frontier_edges(ops, traces)
        self.assertLess(len(compact), len(dense))
        self.assertNotIn((0, 3), compact)
        self.assertIn((0, 4), compact)  # Needed only by the second layout.
        graph = SimpleNamespace(ops=ops, memory=compact, edges=compact.copy())
        audit_graph(graph, traces, stable_store_slots=True, frontier=True)
        for times in product(range(3), repeat=len(ops)):

            def allowed(edges):
                return all(times[b] >= times[a] + lag for (a, b), lag in edges.items())

            self.assertEqual(allowed(compact), allowed(dense))
        with self.assertRaises(ValueError):
            verify_frontier(ops, {**compact, (3, 4): 0}, dense)
        with self.assertRaises(ValueError):
            verify_frontier(ops, {k: v for k, v in compact.items() if k != (2, 3)}, dense)
        del graph.edges[0, 4]
        with self.assertRaises(ValueError):
            audit_graph(graph, traces, stable_store_slots=True, frontier=True)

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
