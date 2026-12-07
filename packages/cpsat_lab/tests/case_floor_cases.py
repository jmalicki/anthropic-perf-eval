"""Independent exhaustive calendars and mutation controls for conditional DAG floors."""

import itertools
import unittest

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab import apply_case_issue_floor, apply_choice_resource_span, case_issue_floor, choice_resource_span
from cpsat_lab._model import snapshot


def fixture():
    model = cp_model.CpModel()
    end = model.new_int_var(-2, 8, "finish")
    a, b, spare = [model.new_bool_var(name) for name in ("a", "b", "unrelated")]
    route = model.add_exactly_one(~a, b)
    engines = [[], []]
    for guard, sizes in ((~a, (3, 2)), (b, (2, 3))):
        previous = []
        for engine, size in enumerate(sizes):
            ticks = [model.new_int_var(-2, 5, "") for _ in range(size)]
            for tick in ticks:
                engines[engine].append(model.new_optional_fixed_size_interval_var(tick, 1, guard, ""))
                model.add(end >= tick + 1).only_enforce_if(guard)
                for pred in previous:
                    model.add(tick >= pred + 1).only_enforce_if(guard)
            previous = ticks
    # This job has a temporal relation to end, but its presence is not proved by either arm.
    tick = model.new_int_var(0, 5, "")
    engines[0].append(model.new_optional_fixed_size_interval_var(tick, 1, spare, ""))
    model.add(end >= tick + 1).only_enforce_if(spare)
    ports = [model.add_cumulative(jobs, [1] * len(jobs), 1).index for jobs in engines]
    model.minimize(end)
    return model, {"end": end.index, "exactly_one": route.index, "cumulatives": ports}


class CaseFloorTests(unittest.TestCase):
    def test_exhaustive_cases_and_export(self):
        model, args = fixture()
        source = snapshot(model)
        cert = case_issue_floor(source, **args)
        for arm, (left, right) in zip(cert["arms"], ((3, 2), (2, 3)), strict=True):
            expected = min(
                max(b) + 1
                for a in itertools.combinations(range(-2, 6), left)
                for b in itertools.combinations(range(-2, 6), right)
                if max(a) < min(b)
            )
            self.assertEqual(arm["floor"], expected)
            self.assertEqual(len(arm["intervals"]), 5)
        self.assertEqual(cert["floor"], 3)
        result = cp_model_pb2.CpModelProto.FromString(apply_case_issue_floor(source, cert))
        row = result.constraints[-1]
        self.assertEqual(list(row.linear.domain), [3, (1 << 63) - 1])
        self.assertFalse(row.enforcement_literal)
        del result.constraints[-1]
        self.assertEqual(result, cp_model_pb2.CpModelProto.FromString(source))
        self.assertEqual(snapshot(model), source)
        cert["floor"] += 1
        with self.assertRaisesRegex(ValueError, "does not reproduce"):
            apply_case_issue_floor(source, cert)

    def test_missing_end_proof_and_case_guards(self):
        model, args = fixture()
        proto = cp_model_pb2.CpModelProto.FromString(snapshot(model))
        end = args["end"]
        for row in proto.constraints:
            if row.HasField("linear") and end in row.linear.vars and row.enforcement_literal[0] < 0:
                row.ClearField("linear")
                row.ClearField("enforcement_literal")
                row.bool_and.SetInParent()
        cert = case_issue_floor(proto, **args)
        self.assertEqual(cert["floor"], -2)
        self.assertEqual(cert["arms"][0]["intervals"], [])
        proto.constraints[args["exactly_one"]].enforcement_literal.append(2)
        with self.assertRaises(ValueError):
            case_issue_floor(proto, **args)

    def test_choice_resource_span_prices_negative_literal_relative_to_a_movable_origin(self):
        model = cp_model.CpModel()
        start = model.new_int_var(-1, 1, "start")
        end = model.new_int_var(-1, 7, "end")
        a, b, helper = [model.new_bool_var(n) for n in ("a", "b", "helper")]
        route = model.add_exactly_one(~a, b)
        model.add_implication(~a, helper)
        intervals = []
        for guard in (helper, helper, helper, b):
            clock = model.new_int_var(-1, 7, "")
            intervals.append(model.new_optional_fixed_size_interval_var(clock, 1, guard, ""))
            model.add(clock >= start + 1).only_enforce_if(guard)
            model.add(end >= clock + 2).only_enforce_if(guard)
        resource = model.add_cumulative(intervals, [1] * len(intervals), 2)
        model.minimize(100 * end + start)
        args = {"before": start.index, "after": end.index, "exactly_one": route.index, "cumulatives": [resource.index]}
        source = snapshot(model)
        proof = choice_resource_span(source, **args)
        self.assertEqual([arm["lag"] for arm in proof["arms"]], [4, 3])
        result = cp_model_pb2.CpModelProto.FromString(apply_choice_resource_span(source, proof))
        added = result.constraints[-1].linear
        self.assertEqual(dict(zip(added.vars, added.coeffs, strict=True)), {start.index: -1, end.index: 1, a.index: 1})
        self.assertEqual(added.domain[0], 4)

        # Enumerate schedules independently, including the optional helper being
        # true when it is not forced. Every original schedule must satisfy the cut.
        minima = {}
        for choice, donated in ((0, 1), (1, 0), (1, 1)):
            count = 3 * donated + choice
            for origin in range(-1, 2):
                spans = []
                for clocks in itertools.product(range(origin + 1, 6), repeat=count):
                    if any(clocks.count(t) > 2 for t in clocks):
                        continue
                    finish = max(clocks) + 2
                    spans.append(finish - origin)
                    self.assertGreaterEqual(finish - origin + choice, 4)
                minima[choice] = min(minima.get(choice, 10), min(spans))
        self.assertEqual(minima, {0: 4, 1: 3})
        del result.constraints[-1]
        self.assertEqual(result, cp_model_pb2.CpModelProto.FromString(source))
        proof["arms"][0]["windows"][0]["intervals"].pop()
        with self.assertRaisesRegex(ValueError, "does not reproduce"):
            apply_choice_resource_span(source, proof)
        weaker = cp_model_pb2.CpModelProto.FromString(source)
        weaker.constraints[1].Clear()
        weaker.constraints[1].bool_or.literals.extend([a.index, ~a.index])
        self.assertLess(choice_resource_span(weaker, **args)["arms"][0]["lag"], 4)
        with self.assertRaisesRegex(ValueError, "distinct"):
            choice_resource_span(source, **(args | {"after": start.index}))

    def test_private_end_links_are_proved_per_arm(self):
        def project(swapped_guard=False, missing_link=False):
            model = cp_model.CpModel()
            a, b = [model.new_bool_var(name) for name in ("a", "b")]
            route = model.add_exactly_one(~a, b)
            end = model.new_int_var(0, 6, "global_end")
            resources = []
            for arm, (guard, jobs) in enumerate(((~a, 3), (b, 2))):
                local_end = model.new_int_var(1, 6, f"local_end_{arm}")
                through = model.new_int_var(0, 6, f"handoff_{arm}")
                if arm != 0 or not missing_link:
                    model.add(end >= through).only_enforce_if(b if arm == 0 and swapped_guard else guard)
                model.add(through >= local_end)
                ticks = [model.new_int_var(0, 5, f"start_{arm}_{j}") for j in range(jobs)]
                intervals = [model.new_fixed_size_interval_var(tick, 1, "") for tick in ticks]
                for tick in ticks:
                    model.add(local_end >= tick + 1)
                resources.append(model.add_cumulative(intervals, [1] * jobs, 1).index)
            model.minimize(end)
            args = {"end": end.index, "exactly_one": route.index, "cumulatives": resources}
            self.assertEqual(case_issue_floor(model, **args)["floor"], 0)
            proof = case_issue_floor(model, **args, implied_clocks=True)
            apply_case_issue_floor(model, proof)
            actual = []
            for chosen in (~a, b):
                trial = model.clone()
                trial.add_bool_or([chosen])
                solver = cp_model.CpSolver()
                solver.parameters.num_workers = 1
                solver.parameters.max_deterministic_time = 1.0
                self.assertEqual(solver.solve(trial), cp_model.OPTIMAL)
                actual.append(solver.value(end))
            floors = [arm["floor"] for arm in proof["arms"]]
            self.assertEqual(floors, actual)
            return floors

        self.assertEqual(project(), [3, 2])
        self.assertEqual(project(swapped_guard=True), [0, 3])
        self.assertEqual(project(missing_link=True), [0, 2])

    def test_implied_presence_and_transitive_completion(self):
        def project(link, lag, endpoint_lag, guarded):
            model = cp_model.CpModel()
            a, b, helper, present = [model.new_bool_var(name) for name in ("a", "b", "helper", "present")]
            route = model.add_exactly_one(~a, b)
            model.add_implication(~a, helper)
            if link:
                model.add_bool_or([~helper, present]).only_enforce_if(b if guarded else ~a)
            end = model.new_int_var(0, 8, "end")
            observer = model.new_int_var(0, 7, "observer")
            model.add(end >= observer + endpoint_lag)
            intervals = []
            for i in range(3):
                tick = model.new_int_var(0, 7, f"job{i}")
                intervals.append(model.new_optional_fixed_size_interval_var(tick, 1, present, ""))
                model.add(observer >= tick + lag).only_enforce_if(~a)
            resource = model.add_cumulative(intervals, [1, 1, 1], 1)
            model.minimize(end)
            args = {"end": end.index, "exactly_one": route.index, "cumulatives": [resource.index]}
            original = case_issue_floor(model, **args)
            self.assertEqual([len(arm["intervals"]) for arm in original["arms"]], [0, 0])
            proof = case_issue_floor(model, **args, implied_clocks=True)
            apply_case_issue_floor(model, proof)
            return [arm["floor"] for arm in proof["arms"]]

        self.assertEqual(project(True, 0, 1, False), [3, 0])
        self.assertEqual(project(False, 0, 1, False), [0, 0])
        self.assertEqual(project(True, -1, 1, False), [0, 0])
        self.assertEqual(project(True, 0, 0, False), [0, 0])
        self.assertEqual(project(True, 1, 0, False), [3, 0])
        self.assertEqual(project(True, 0, 1, True), [0, 0])


if __name__ == "__main__":
    unittest.main()
