"""Check selected rows, boundary masks, and lifted Boolean assignments."""

import unittest
from importlib.util import find_spec
from itertools import product

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab import audit_boolean_separator, project_boolean_separator


class BooleanSeparatorAuditCases(unittest.TestCase):
    def test_signed_guard_and_outside_references(self):
        model = cp_model.CpModel()
        hidden, boundary, outside = [model.new_bool_var(name) for name in ("h", "b", "x")]
        model.add_bool_or(~outside, boundary).only_enforce_if(~hidden)
        model.add_bool_and(~outside)
        audit = audit_boolean_separator(model, hidden=[hidden.index], boundary=[boundary.index])

        self.assertFalse(audit.can_project)
        (row,) = audit.rows
        self.assertEqual(row.index, 0)
        self.assertEqual(row.kind, "bool_or")
        self.assertEqual(row.variables, (hidden.index, boundary.index, outside.index))
        self.assertEqual(row.body_literals, ((~outside).index, boundary.index))
        self.assertEqual(row.enforcement_literals, ((~hidden).index,))
        self.assertEqual(row.outside, (outside.index,))
        self.assertTrue(row.supported)
        with self.assertRaisesRegex(ValueError, "blocked rows \\[0\\]"):
            project_boolean_separator(model, hidden=[hidden.index], boundary=[boundary.index])

    def test_transitive_interval_references_and_unrelated_unsupported_row(self):
        model = cp_model.CpModel()
        hidden = model.new_bool_var("h")
        start = model.new_int_var(0, 10, "start")
        interval = model.new_optional_fixed_size_interval_var(start, 2, ~hidden, "task")
        model.add_no_overlap([interval])
        model.add_abs_equality(start, start)
        audit = audit_boolean_separator(model, hidden=[hidden.index], boundary=[])

        self.assertFalse(audit.can_project)
        self.assertEqual([row.kind for row in audit.rows], ["interval", "no_overlap"])
        for row in audit.rows:
            self.assertFalse(row.supported)
            self.assertEqual(row.outside, (start.index,))

    def test_legacy_element_default_index_and_target_are_references(self):
        proto = cp_model_pb2.CpModelProto()
        proto.variables.add(domain=[0, 1])
        proto.variables.add(domain=[0, 1])
        element = proto.constraints.add().element
        element.vars.extend([1, 1])
        audit = audit_boolean_separator(proto, hidden=[0], boundary=[1])
        self.assertFalse(audit.can_project)
        (row,) = audit.rows
        self.assertEqual(row.kind, "element")
        self.assertEqual(row.variables, (0, 1))
        self.assertFalse(row.supported)

    def test_unset_row_audits_hidden_guard(self):
        proto = cp_model_pb2.CpModelProto()
        proto.variables.add(domain=[0, 1])
        proto.constraints.add(enforcement_literal=[-1])
        audit = audit_boolean_separator(proto, hidden=[0], boundary=[])

        self.assertFalse(audit.can_project)
        self.assertEqual(audit.rows[0].enforcement_literals, (-1,))

    def test_model_level_obstructions_and_bad_inputs(self):
        model = cp_model.CpModel()
        x = model.new_bool_var("x")
        non_boolean = model.new_int_var(0, 2, "n")
        model.add_assumption(~x)
        model.maximize(x)
        audit = audit_boolean_separator(model, hidden=[x.index], boundary=[])
        self.assertEqual(audit.hidden_assumptions, ((~x).index,))
        self.assertEqual(audit.hidden_objective_variables, (x.index,))
        self.assertFalse(audit.can_project)
        with self.assertRaisesRegex(ValueError, "disjoint and unique"):
            audit_boolean_separator(model, hidden=[x.index], boundary=[x.index])
        with self.assertRaisesRegex(ValueError, "invalid separator variable index"):
            audit_boolean_separator(model, hidden=[(~x).index], boundary=[])
        with self.assertRaisesRegex(ValueError, "Boolean or fixed Boolean domain"):
            audit_boolean_separator(model, hidden=[non_boolean.index], boundary=[])


@unittest.skipUnless(find_spec("z3"), "install the separator extra to test projection")
class BooleanSeparatorProjectionCases(unittest.TestCase):
    def test_projection_matches_exhaustive_oracle(self):
        model = cp_model.CpModel()
        h, j, a, b, c = [model.new_bool_var(name) for name in "hjabc"]
        model.add_bool_xor(h, ~j, a)
        model.add_at_most_one(~h, ~j)
        model.add_exactly_one(j, b)
        model.add_bool_and(~h, b).only_enforce_if(a, ~c)
        model.add_bool_or(h, ~a).only_enforce_if(c, ~b)
        model.add_linear_expression_in_domain(2 * h - j, cp_model.Domain.from_values([-1, 2]))
        # Independent rows belong to the outer model.
        model.add_bool_and(a, b, c)

        expected = {}
        for hv, jv, av, bv, cv in product((0, 1), repeat=5):
            if (
                (hv + 1 - jv + av) % 2 == 1
                and 2 - hv - jv <= 1
                and jv + bv == 1
                and (not av or cv or (not hv and bv))
                and (not cv or bv or hv or not av)
                and 2 * hv - jv in (-1, 2)
            ):
                expected[(cv, bv, av)] = (hv, jv)
        self.assertTrue(expected)
        original = str(model.proto)
        projection = project_boolean_separator(model, hidden=[j.index, h.index], boundary=[c.index, b.index, a.index])
        self.assertTrue(projection.complete)
        self.assertEqual(projection.extensions, expected)
        self.assertEqual(set(projection.infeasible_masks), set(product((0, 1), repeat=3)) - expected.keys())
        self.assertEqual(str(model.proto), original)

    def test_empty_boundary_and_fixed_domain(self):
        model = cp_model.CpModel()
        h = model.new_constant(0)
        model.add_bool_and(h)
        projection = project_boolean_separator(model, hidden=[h.index], boundary=[])
        self.assertTrue(projection.complete)
        self.assertEqual(projection.infeasible_masks, ((),))
        self.assertEqual(projection.extensions, {})

    def test_wide_coefficients_and_fixed_boundary(self):
        model = cp_model.CpModel()
        x = model.new_bool_var("x")
        y = model.new_bool_var("y")
        fixed = model.new_constant(1)
        weight = 2**45
        model.add(weight * x - (weight + 1) * y == -fixed)
        projection = project_boolean_separator(model, hidden=[x.index], boundary=[y.index, fixed.index])

        self.assertTrue(projection.complete)
        self.assertEqual(projection.extensions, {(1, 1): (1,)})
        self.assertEqual(projection.infeasible_masks, ((0, 0), (0, 1), (1, 0)))

    def test_wide_multi_interval_row_and_pseudo_boolean_constraint(self):
        model = cp_model.CpModel()
        x, y, b = [model.new_bool_var(name) for name in "xyb"]
        weight = 2**31
        model.add_linear_expression_in_domain(-weight * x + 4 * y + 4 * b, cp_model.Domain.from_values([8, 8 - weight]))
        model.add_at_most_one(x, y)
        projection = project_boolean_separator(model, hidden=[x.index, y.index], boundary=[b.index])

        self.assertTrue(projection.complete)
        self.assertEqual(projection.extensions, {(1,): (0, 1)})
        self.assertEqual(projection.infeasible_masks, ((0,),))

    def test_empty_bodies_under_guards(self):
        model = cp_model.CpModel()
        h = model.new_bool_var("h")
        b = model.new_bool_var("b")
        model.add_bool_or([]).only_enforce_if(h, b)
        model.add_bool_and([]).only_enforce_if(~h)
        model.add(h == 1)
        projection = project_boolean_separator(model, hidden=[h.index], boundary=[b.index])

        self.assertTrue(projection.complete)
        self.assertEqual(projection.extensions, {(0,): (1,)})
        self.assertEqual(projection.infeasible_masks, ((1,),))

    def test_limits_leave_unresolved_masks_visible(self):
        model = cp_model.CpModel()
        x, b = [model.new_bool_var(name) for name in "xb"]
        model.add(x == b)
        with self.assertRaisesRegex(ValueError, "exceeds max_boundary_size"):
            project_boolean_separator(model, hidden=[x.index], boundary=[b.index], max_boundary_size=0)

        projection = project_boolean_separator(model, hidden=[x.index], boundary=[b.index], resource_limit=1)
        self.assertFalse(projection.complete)
        self.assertEqual(projection.extensions, {})
        self.assertEqual(projection.infeasible_masks, ())
        self.assertEqual(projection.unresolved_masks, ((0,), (1,)))
