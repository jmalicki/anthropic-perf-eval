"""Exercise the native hint study's CLI staging without running full solves."""

import json
import sys
import unittest
from contextlib import redirect_stdout
from gzip import compress
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import study


class EncodingArm(unittest.TestCase):
    def test_explicit_encoding_arm_runs_after_clock_completion(self):
        proto = study.cp_model_pb2.CpModelProto()
        for tag, domain in (
            ("makespan", [882, 883]),
            ("c1", [17, 21]),
            ("shift_1", [0, 1]),
            ("scratch", [27, 29]),
        ):
            proto.variables.add(name=tag).domain.extend(domain)
        proto.objective.vars.append(0)
        proto.objective.coeffs.append(1)
        proto.objective.scaling_factor = 1
        incumbent = [883, 17, 0, 27]
        proto.solution_hint.vars.extend(range(len(incumbent)))
        proto.solution_hint.values.extend(incumbent)
        raw = proto.SerializeToString()
        digest = sha256(raw).hexdigest()
        archived_windows = {"cumul_flow": {"members": [{"guards": [2]}]}}
        clock_hint = {0: 882, 1: 17, 2: 0}
        encoding_hint = {0: 882, 2: 1}
        clock_values = [882, 17, 0, 27]
        encoding_values = [882, 21, 1, 29]

        for clock_completion in (clock_values, []):
            for encoding_completion in (encoding_values, []):
                with (
                    self.subTest(
                        clock_completion=bool(clock_completion), encoding_completion=bool(encoding_completion)
                    ),
                    TemporaryDirectory() as temp,
                ):
                    root = Path(temp)
                    model = root / "native.pb.gz"
                    model.write_bytes(compress(raw))
                    receipt = root / "receipt.json"
                    receipt.write_text(json.dumps({"source_sha256": digest, "h881": {"deficit": 7}}))
                    certificate = root / "windows.json"
                    certificate.write_text(
                        json.dumps(
                            {"source_sha256": digest, "proposal": {"excluded_resource_windows": archived_windows}}
                        )
                    )
                    out = root / "out"
                    argv = [
                        "study.py",
                        str(model),
                        "--out",
                        str(out),
                        "--focus-before",
                        "36",
                        "--open-window-encodings",
                        "--prefer-alu-constants",
                    ]
                    with (
                        patch.object(sys, "argv", argv),
                        patch.object(study, "RECEIPT", receipt),
                        patch.object(study, "WINDOW_CERTIFICATE", certificate, create=True),
                        patch.object(
                            study,
                            "propose",
                            return_value=(
                                clock_hint,
                                {"hint_origin": "retiming proposal", "excluded_resource_windows": {}},
                            ),
                        ),
                        patch.object(
                            study,
                            "complete_hint",
                            return_value=({"status": "OPTIMAL" if clock_completion else "UNKNOWN"}, clock_completion),
                        ) as complete,
                        patch.object(
                            study,
                            "retime_with_encodings",
                            return_value=(
                                encoding_hint,
                                {"status": "OPTIMAL" if encoding_completion else "UNKNOWN"},
                                encoding_completion,
                            ),
                        ) as encode,
                        patch.object(study, "optimize", return_value=({"status": "UNKNOWN"}, [])) as optimize,
                        redirect_stdout(StringIO()),
                    ):
                        study.main()

                    complete.assert_called_once()
                    encode.assert_called_once()
                    self.assertEqual(complete.call_args.args[1], clock_hint)
                    self.assertEqual(encode.call_args.args[1:6], (incumbent, 0, 882, clock_hint, archived_windows))
                    self.assertTrue(encode.call_args.args[6].prefer_alu_constants)
                    self.assertGreater(encode.call_args.args[6].proposal_budget, 0)
                    self.assertGreater(encode.call_args.args[6].completion_budget, 0)
                    best_completion = encoding_completion or clock_completion
                    self.assertEqual(
                        optimize.call_args.args[3],
                        dict(enumerate(best_completion)) if best_completion else encoding_hint,
                    )
                    saved = out / "proposal-solution.json"
                    if best_completion:
                        self.assertEqual(json.loads(saved.read_text()), best_completion)
                    else:
                        self.assertFalse(saved.exists())
                    report = json.loads((out / "report.json").read_text())
                    self.assertIn("hint_completion", report)
                    self.assertEqual(report["encoding_proposal"]["control_source"], "archived_startup_window_audit")


if __name__ == "__main__":
    unittest.main()
