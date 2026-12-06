"""Fixed-schedule scratch repacking tests with overlapping vector versions."""

from copy import deepcopy
import unittest

from scripts.research.scratch_repack import repack, verify
from upstream.tests.frozen_problem import DebugInfo, Machine


WORKLOAD = [
    {"load": [["const", 63, 0], ["const", 78, 8]]},
    {"load": [["vload", 100, 63]], "alu": [["+", 99, 90, 90]]},
    {"load": [["vload", 106, 78]], "store": [["vstore", 78, 100]]},
    {"valu": [["^", 92, 100, 106]]},
    {"load": [["load_offset", 30, 61, 2]]},
    {"store": [["store", 63, 32], ["vstore", 78, 92]]},
]


class ScratchRepackTest(unittest.TestCase):
    def test_overlapping_vectors_exact_replay(self):
        candidate, certificate = repack(WORKLOAD, budget=38)
        self.assertEqual((candidate, certificate), repack(WORKLOAD, budget=38))
        self.assertEqual(certificate, verify(WORKLOAD, candidate, budget=38))
        self.assertEqual(114, certificate["input_scratch_words"])
        self.assertLess(certificate["output_scratch_words"], 38)
        self.assertNotEqual(candidate[1]["alu"][0][2], 90)

        memory = [17 * i + 13 for i in range(16)]
        outcomes = []
        for code in (WORKLOAD, candidate):
            machine = Machine(memory, code, DebugInfo({}))
            machine.run()
            outcomes.append((machine.cycle, machine.mem))
        self.assertEqual(outcomes[0], outcomes[1])
        self.assertEqual((6, [13, 30, 47, 64, 81, 98, 115, 132, 152, 184, 152, 136, 136, 136, 110, 426]), outcomes[0])

    def test_rejects_a_different_reaching_definition(self):
        changed = deepcopy(WORKLOAD)
        changed[1]["alu"][0][2] = 78
        with self.assertRaisesRegex(ValueError, "reaching definition"):
            verify(WORKLOAD, changed)
        changed = deepcopy(WORKLOAD)
        changed[0]["load"][1][2] = 9
        with self.assertRaisesRegex(ValueError, "semantics changed"):
            verify(WORKLOAD, changed)

    def test_refuses_unsupported_or_unplaceable_work(self):
        with self.assertRaisesRegex(ValueError, "Greedy placement failed"):
            repack(WORKLOAD, budget=7)
        with self.assertRaisesRegex(ValueError, "outside limit"):
            repack(WORKLOAD, source_words=113)
        with self.assertRaisesRegex(ValueError, "Unsupported straight-line slot"):
            repack([{"flow": [["jump", 0]]}])
        with self.assertRaisesRegex(ValueError, "Concurrent scratch write"):
            repack([{"load": [["vload", 8, 0], ["const", 9, 4]]}])


if __name__ == "__main__":
    unittest.main()
