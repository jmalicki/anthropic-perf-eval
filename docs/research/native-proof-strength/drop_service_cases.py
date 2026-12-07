"""Check the source preservation assumptions in the drop-aware endpoint proof."""

import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ortools.sat import cp_model_pb2

import drop_service
from drop_service import ALU, check_replacements, middle_optional_terms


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

    def test_middle_optional_terms_use_both_endpoints_of_each_window(self):
        optional = {1: (3, 20), 2: (4, 20), 3: (13, 20), 4: (14, 4), 5: (14, 3)}
        self.assertEqual(middle_optional_terms(optional, 4), [(2, 1), (3, 1), (4, 1)])
        self.assertEqual(middle_optional_terms(optional, 14), [(4, 1)])

    def test_build_failure_leaves_the_output_available_for_retry(self):
        with TemporaryDirectory() as scratch:
            folder = Path(scratch)
            witness = folder / "witness.json.gz"
            witness.write_bytes(gzip.compress(b"{}"))
            output = folder / "new-output"
            args = ["drop_service.py", str(folder / "source.pb"), str(witness), str(output)]
            with (
                patch("sys.argv", args),
                patch("builtins.print"),
                patch.object(drop_service, "read_model", return_value=b"test"),
                patch.object(
                    drop_service, "build", side_effect=[ValueError("unexpected native source"), (None, None, {}, {})]
                ),
            ):
                with self.assertRaisesRegex(ValueError, "unexpected native source"):
                    drop_service.main()
                self.assertFalse(output.exists())
                drop_service.main()
            self.assertTrue((output / "construction.json").is_file())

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
