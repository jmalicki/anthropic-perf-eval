"""Pure protobuf checks for exact terminal date and signed mode channeling."""

from itertools import product
import unittest

from ortools.sat import cp_model_pb2

from exact_terminal_shifts import conjunction, date_event
from joint_flow import replay


class ExactTerminalShifts(unittest.TestCase):
    def test_reification_has_one_extension_even_at_another_terminal_date(self):
        model = cp_model_pb2.CpModelProto()
        model.variables.add(domain=[7, 9])  # makespan
        model.variables.add(domain=[0, 8])  # store clock
        model.variables.add(domain=[0, 1])  # native mode
        date = date_event(model, 1, 0, 2, [9, 7, 0])
        conjunction(model, "test_active_shift", date, 2, False)
        for goal, owner, bit in product(range(7, 10), range(9), (0, 1)):
            feasible = [
                [is_date, is_shift]
                for is_date, is_shift in product((0, 1), repeat=2)
                if not replay(model, [goal, owner, bit, is_date, is_shift])["violations"]
            ]
            on_date = int(goal - owner == 2)
            self.assertEqual(feasible, [[on_date, on_date * bit]], (goal, owner, bit))

    def test_signed_source_presence(self):
        model = cp_model_pb2.CpModelProto()
        model.variables.add(domain=[0, 1])
        model.variables.add(domain=[0, 1])
        auxiliary = conjunction(model, "test_negative_presence", 0, ~1, False)
        self.assertEqual(auxiliary, 2)
        for on_date, shift, value in product((0, 1), repeat=3):
            valid = not replay(model, [on_date, shift, value])["violations"]
            self.assertEqual(valid, value == on_date * (1 - shift))

    def test_five_choice_exact_endpoint_relation(self):
        # Full-model demand and capacity premises, with no owner or mode fixes.
        middle_ticks = 882 - 4 - 3
        alu_capacity = 12
        scalar_lanes_per_shift = 8
        startup_alu_capacity = 4 * alu_capacity
        max_terminal_opportunities = 2 * 3 + 2
        middle_alu_after_fixed_demand = middle_ticks * alu_capacity - 3239
        vector_outside_middle_required = 6177 + 5 - middle_ticks * 6
        max_shifts_outside_terminal = (middle_alu_after_fixed_demand + startup_alu_capacity) // scalar_lanes_per_shift
        # The four-tick frontier also proves at most 14 compulsory vectors.
        frontier = {11: 42, 12: 38, 13: 30, 14: 22}
        cases = [
            (terminal_opportunities, shifts_outside_terminal, startup_vectors)
            for terminal_opportunities, shifts_outside_terminal, startup_vectors in product(
                range(max_terminal_opportunities + 1), range(max_shifts_outside_terminal + 1), range(15)
            )
            if scalar_lanes_per_shift * shifts_outside_terminal
            <= middle_alu_after_fixed_demand + frontier.get(startup_vectors, startup_alu_capacity)
            and shifts_outside_terminal + startup_vectors + terminal_opportunities >= vector_outside_middle_required
        ]
        self.assertEqual(cases, [(8, 910, 14), (8, 911, 13), (8, 912, 12)])


if __name__ == "__main__":
    unittest.main()
