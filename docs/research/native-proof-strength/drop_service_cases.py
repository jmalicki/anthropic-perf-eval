"""Check the source preservation assumptions in the drop-aware endpoint proof."""

import unittest

from ortools.sat import cp_model_pb2

from drop_service import ALU, check_replacements


class DropService(unittest.TestCase):
    def test_a_drop_replaces_only_its_cumulative_occurrence(self):
        source = cp_model_pb2.CpModelProto()
        source.variables.add(domain=[0, 30])
        interval = source.constraints.add(name="issue").interval
        interval.start.vars.append(0)
        interval.start.coeffs.append(1)
        interval.end.CopyFrom(interval.start)
        interval.end.offset = 1
        interval.size.offset = 1
        resource = source.constraints.add(name=ALU).cumulative
        resource.intervals.append(0)
        resource.demands.add(offset=1)
        resource.capacity.offset = 12
        selection = [{"resource": ALU, "position": 0}]
        relaxed = cp_model_pb2.CpModelProto()
        relaxed.CopyFrom(source)
        clone = relaxed.constraints.add(name="clone")
        clone.interval.CopyFrom(interval)
        relaxed.constraints[1].cumulative.intervals[0] = 2
        check_replacements(source, relaxed, selection)
        clone.interval.start.offset = 1
        with self.assertRaisesRegex(ValueError, "lost the original timing"):
            check_replacements(source, relaxed, selection)
        clone.interval.start.offset = 0
        relaxed.constraints[0].interval.size.offset = 2
        with self.assertRaisesRegex(ValueError, "changed a native row"):
            check_replacements(source, relaxed, selection)

    def test_seed_mix_forces_six_vector_and_at_least_five_alu_drops(self):
        cost = []
        for opportunities in range(9):
            for terminal_shifts in range(opportunities + 1):
                for scalar in range(15):
                    for vector in range(7):
                        if scalar + 8 * terminal_shifts >= 5 and vector + opportunities - terminal_shifts >= 14:
                            cost.append((scalar + vector, vector, opportunities, terminal_shifts))
        self.assertEqual(min(cost)[0], 11)
        self.assertEqual({(vector, c, x) for _, vector, c, x in cost}, {(6, 8, 0)})


if __name__ == "__main__":
    unittest.main()
