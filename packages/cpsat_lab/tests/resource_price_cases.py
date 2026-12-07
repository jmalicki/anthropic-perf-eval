"""Exhaustively check additive resource prices against small original workloads."""

import unittest
from collections import Counter
from itertools import product
from unittest.mock import patch

from ortools.sat.python import cp_model

from cpsat_lab.resource_prices import price_unit_window


def price(model, before, after, resource, *groups):
    return price_unit_window(
        model,
        before=before.index,
        after=after.index,
        resource_row=resource.index,
        release=1,
        tail=1,
        exactly_one=(group.index for group in groups),
    )


def place_in_window(model, start, before, after, guard=None):
    lower = model.add(start >= before + 1)
    upper = model.add(start <= after - 1)
    if guard is not None:
        lower.only_enforce_if(guard)
        upper.only_enforce_if(guard)


def two_groups():
    model = cp_model.CpModel()
    before = model.new_int_var(0, 1, "before")
    after = model.new_int_var(0, 4, "after")
    left_zero, left_one, right_zero, right_not_one, foreign = (
        model.new_bool_var(name) for name in ("l0", "l1", "r0", "not_r1", "foreign")
    )
    right_one = ~right_not_one
    groups = model.add_exactly_one(left_zero, left_one), model.add_exactly_one(right_zero, right_one)
    # The mandatory shared interval enters the window through either group.
    # The promoted interval enters in every left arm, but neither of those
    # facts is individually visible in the unconditional difference graph.
    specifications = (
        ("always", None, (None,)),
        ("promoted", None, (left_zero, left_one)),
        ("left", left_one, (left_one,)),
        ("right", right_one, (right_one,)),
        ("shared", None, (left_one, right_one)),
        ("foreign", foreign, (foreign,)),
    )
    intervals = {}
    for name, present, guards in specifications:
        start = model.new_int_var(0, 3, name)
        if present is None:
            slot = model.new_fixed_size_interval_var(start, 1, name)
        else:
            slot = model.new_optional_fixed_size_interval_var(start, 1, present, name)
        for guard in guards:
            place_in_window(model, start, before, after, guard)
        intervals[name] = slot
    resource = model.add_cumulative(intervals.values(), [1] * len(intervals), 2)
    return model, before, after, resource, groups, intervals, left_one, right_one


class ResourcePriceCases(unittest.TestCase):
    def test_two_group_price_counts_each_job_once_and_is_exhaustively_entailed(self):
        model, before, after, resource, groups, intervals, left_one, right_one = two_groups()
        original = str(model.proto)
        with patch.object(cp_model.CpSolver, "solve", side_effect=AssertionError("price proof tried to solve")):
            left_first = price(model, before, after, resource, *groups)
            right_first = price(model, before, after, resource, *reversed(groups))
        self.assertEqual(str(model.proto), original)
        row_by_name = {name: slot.index for name, slot in intervals.items()}
        for claim in (left_first, right_first):
            self.assertEqual(claim.common_jobs, (row_by_name["always"], row_by_name["promoted"]))
            self.assertEqual((claim.release, claim.tail, claim.capacity), (1, 1, 2))
            groups_charged = [{job for _, jobs in group for job in jobs} for group in claim.groups]
            self.assertTrue(groups_charged[0].isdisjoint(groups_charged[1]))
            self.assertNotIn(row_by_name["foreign"], set.union(*groups_charged))
        self.assertEqual(dict(left_first.groups[0])[left_one.index], (row_by_name["left"], row_by_name["shared"]))
        self.assertEqual(dict(left_first.groups[1])[right_one.index], (row_by_name["right"],))
        self.assertEqual(dict(right_first.groups[0])[right_one.index], (row_by_name["right"], row_by_name["shared"]))
        self.assertEqual(dict(right_first.groups[1])[left_one.index], (row_by_name["left"],))

        # Enumerate every choice valuation and every feasible combination of
        # anchor and issue clocks. This evaluates the fixture's original
        # semantics directly, independently of the proof graph and job parser.
        cases = Counter()
        for left, right, foreign, a, b in product(range(2), range(2), range(2), range(2), range(5)):
            # Source row order: always, promoted, left, right, shared, foreign.
            active = (True, True, left, right, True, foreign)
            required = (True, True, left, right, left or right, foreign)
            domains = [range(a + 1, b) if inside else range(4) for inside in required]
            for values in product(*domains):
                occupied = Counter(t for t, enabled in zip(values, active, strict=True) if enabled)
                if any(count > 2 for count in occupied.values()):
                    continue
                cases[left, right] += 1
                inside_rows = {
                    slot.index
                    for slot, t, enabled in zip(intervals.values(), values, active, strict=True)
                    if enabled and a < t < b
                }
                for claim, modes in (
                    (left_first, (left, right)),
                    (right_first, (right, left)),
                ):
                    jobs = [
                        *claim.common_jobs,
                        *(job for group, mode in zip(claim.groups, modes, strict=True) for job in group[mode][1]),
                    ]
                    self.assertEqual(len(jobs), len(set(jobs)))
                    self.assertLessEqual(set(jobs), inside_rows)
                    self.assertLessEqual(len(jobs), claim.capacity * (b - a - claim.release - claim.tail + 1))
        self.assertEqual(set(cases), set(product(range(2), repeat=2)))

    def test_compiled_linear_bound_matches_the_signed_counts_on_all_assignments(self):
        model, before, after, resource, groups, _, left_one, right_one = two_groups()
        claim = price(model, before, after, resource, *groups)
        terms, lower = claim.linear_bound()
        for a, b, left, right in product(range(2), range(5), range(2), range(2)):
            values = {before.index: a, after.index: b, left_one.index: left, ~right_one.index: 1 - right}
            selected = [claim.groups[0][left], claim.groups[1][right]]
            jobs = len(claim.common_jobs) + sum(len(extra) for _, extra in selected)
            expected = claim.capacity * (b - a - claim.release - claim.tail + 1) >= jobs
            self.assertEqual(sum(c * values[v] for v, c in terms) >= lower, expected)

    def test_accepts_guaranteed_nonempty_signed_group_without_common_jobs(self):
        model = cp_model.CpModel()
        before = model.new_int_var(0, 1, "before")
        after = model.new_int_var(0, 4, "after")
        select = model.new_bool_var("select")
        group = model.add_exactly_one(select, ~select)
        slots = []
        for i, guard in enumerate((select, ~select)):
            t = model.new_int_var(0, 3, f"t{i}")
            slots.append(model.new_optional_fixed_size_interval_var(t, 1, guard, f"issue{i}"))
            place_in_window(model, t, before, after, guard)
        resource = model.add_cumulative(slots, [1, 1], 1)
        claim = price(model, before, after, resource, group)
        self.assertEqual(claim.common_jobs, ())
        self.assertEqual(claim.linear_bound(), (((after.index, 1), (before.index, -1)), 2))
        self.assertEqual(claim.groups, (((select.index, (slots[0].index,)), (~select.index, (slots[1].index,))),))

    def test_rejects_an_empty_branch_with_a_negative_signed_window(self):
        model = cp_model.CpModel()
        before = model.new_int_var(0, 1, "before")
        after = model.new_int_var(0, 4, "after")
        select = model.new_bool_var("select")
        group = model.add_exactly_one(select, ~select)
        t = model.new_int_var(0, 3, "t")
        slot = model.new_optional_fixed_size_interval_var(t, 1, select, "only")
        place_in_window(model, t, before, after, select)
        resource = model.add_cumulative([slot], [1], 1)
        # select=0, before=1, after=0, t=0 is a feasible source assignment.
        # An emitted price with a zero RHS would incorrectly require 0 <= -2.
        with self.assertRaisesRegex(ValueError, "window could be empty"):
            price(model, before, after, resource, group)

    def test_rejects_an_at_most_one_row_as_a_complete_choice(self):
        model, before, after, resource, _, _, left_one, right_one = two_groups()
        partial = model.add_at_most_one(left_one, right_one)
        with self.assertRaisesRegex(ValueError, "unguarded exactly-one"):
            price(model, before, after, resource, partial)
