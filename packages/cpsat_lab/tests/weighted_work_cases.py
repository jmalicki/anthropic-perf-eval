"""Check weighted resource activation prices without relying on a solver."""

import unittest
from dataclasses import replace
from itertools import product
from unittest.mock import patch

from ortools.sat.python import cp_model

from cpsat_lab import ActivationCharge, weighted_resource_work


def workload():
    model = cp_model.CpModel()
    shift, setup, old0, new0, old1, new1 = (
        model.new_bool_var(name) for name in ("shift", "setup", "old0", "new0", "old1", "new1")
    )
    model.add_exactly_one(old0, new0)
    model.add_exactly_one(old1, new1)
    model.add_bool_or(~old0, setup)
    model.add_bool_or(~old1, setup)

    def slot(name, guard=None):
        clock = model.new_int_var(0, 20, name)
        if guard is None:
            return model.new_fixed_size_interval_var(clock, 1, name)
        return model.new_optional_fixed_size_interval_var(clock, 1, guard, name)

    setup_slot = slot("setup-issue", setup)
    scalar = [slot("common"), *(slot(f"shift-{i}", shift) for i in range(3)), setup_slot]
    vector = [slot("vector", ~shift), slot("new0-issue", new0), slot("new1-issue", new1)]
    alu = model.add_cumulative(scalar, [1] * len(scalar), 2)
    valu = model.add_cumulative(vector, [1] * len(vector), 1)
    return model, {alu.index: 1, valu.index: 3}, [s.index for s in scalar + vector], setup_slot.index


class WeightedWorkCases(unittest.TestCase):
    def test_complementary_and_joint_prices_match_exhaustive_job_work(self):
        model, resources, _, _ = workload()
        original = str(model.proto)
        with patch.object(cp_model.CpSolver, "solve", side_effect=AssertionError("price tried to solve")):
            proof = weighted_resource_work(model, resources=resources)
            self.assertEqual(proof, weighted_resource_work(model, resources=resources, charges=proof.charges))
        self.assertEqual(str(model.proto), original)
        self.assertEqual((proof.capacity, proof.counted_issues), (5, 8))
        self.assertEqual((proof.unconditional_work, proof.complementary_work, proof.joint_work), (1, 3, 1))
        values = []
        # Every allowed mode fits the original resources by issuing each job
        # at its own tick. Evaluate the original activation costs directly.
        for shift, setup, new0, new1 in product(range(2), repeat=4):
            if not setup and (not new0 or not new1):
                continue
            work = 1 + 3 * shift + 3 * (1 - shift) + setup + 3 * (new0 + new1)
            values.append(work)
            self.assertGreaterEqual(work, proof.minimum_work)
        self.assertEqual(min(values), proof.minimum_work)

    def test_replay_refuses_forged_edges_and_reused_literal_budgets(self):
        model, resources, intervals, setup_slot = workload()
        (charge,) = weighted_resource_work(model, resources=resources).charges
        first, *rest = charge.path
        forged = ActivationCharge(charge.amount, (replace(first, row=len(model.proto.constraints) - 1), *rest))
        with self.assertRaisesRegex(ValueError, "unsupported source implication"):
            weighted_resource_work(model, resources=resources, charges=[forged])
        with self.assertRaisesRegex(ValueError, "remaining literal cost"):
            weighted_resource_work(model, resources=resources, charges=[charge, charge])
        with self.assertRaisesRegex(ValueError, "remaining literal cost"):
            weighted_resource_work(
                model,
                resources=resources,
                intervals=[i for i in intervals if i != setup_slot],
                charges=[charge],
            )

    def test_separate_noncalendar_scope_is_explicit_and_rejects_foreign_intervals(self):
        model, resources, intervals, _ = workload()
        proof = weighted_resource_work(model, resources=resources, intervals=intervals[:1])
        self.assertEqual((proof.minimum_work, proof.counted_issues, proof.capacity), (1, 1, 5))
        source_choice_row = 0
        with self.assertRaisesRegex(ValueError, "not in a supplied cumulative"):
            weighted_resource_work(model, resources=resources, intervals=[source_choice_row])
