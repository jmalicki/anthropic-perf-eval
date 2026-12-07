"""Regression tests for an input path replaced while proof helpers are running."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import study


class SourceBinding(unittest.TestCase):
    def test_replacement_after_first_read(self):
        raw = b"original bytes"
        digest = hashlib.sha256(raw).hexdigest()
        with TemporaryDirectory() as temp:
            source = Path(temp) / "model.pb"
            source.write_bytes(raw)
            seen = []

            def helper(command, *, input, **kwargs):
                source.write_bytes(b"replacement")
                self.assertEqual(input, raw)
                self.assertEqual(command[2], "-")
                seen.append(Path(command[1]).name)
                row = dict(
                    source_sha256=digest,
                    required_arithmetic_lanes=10,
                    weighted_lanes_per_tick=60,
                    three_clock_arithmetic_upper=3,
                    upper=2,
                )
                return SimpleNamespace(stdout=json.dumps(row).encode())

            with patch.object(study.subprocess, "run", side_effect=helper):
                result = study.certificate(source, 6, 3)
            self.assertEqual(seen, ["endpoint.py", "drain.py", "prefix.py"])
            self.assertEqual(result["deficit"], 5)

    def test_solve_rejects_a_different_model_before_inserting_a_bound(self):
        proto = study.cp_model_pb2.CpModelProto()
        proto.variables.add(name="makespan").domain.extend([0, 883])
        proto.objective.vars.append(0)
        proto.objective.coeffs.append(1)
        proto.objective.scaling_factor = 1
        original = proto.SerializeToString()
        with TemporaryDirectory() as temp:
            source = Path(temp) / "model.pb"
            for arm, disagreeing_helper in (("endpoint", "endpoint.py"), ("combined", "prefix.py")):
                with self.subTest(arm=arm):
                    source.write_bytes(original)

                    def helper(command, *, input, **kwargs):
                        source.write_bytes(b"replacement")
                        self.assertEqual(input, original)
                        reported = source.read_bytes() if Path(command[1]).name == disagreeing_helper else input
                        row = dict(
                            source_sha256=hashlib.sha256(reported).hexdigest(),
                            deficit=11,
                            required_arithmetic_lanes=10,
                            weighted_lanes_per_tick=60,
                            three_clock_arithmetic_upper=3,
                            upper=2,
                        )
                        return SimpleNamespace(stdout=json.dumps(row).encode())

                    with patch.object(study.subprocess, "run", side_effect=helper):
                        with self.assertRaisesRegex(ValueError, "source digest mismatch"):
                            study.solve(source, arm)


if __name__ == "__main__":
    unittest.main()
