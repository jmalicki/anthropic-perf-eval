"""Independent exhaustive calendars and mutation controls for conditional DAG floors."""

import itertools
import unittest

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab import apply_case_issue_floor, case_issue_floor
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


if __name__ == "__main__":
    unittest.main()
