"""Exercise diagnostic-file isolation in a child process with the native extension."""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def exercise():
    import scheduler_rs
    from kernel_build_args import args_to_build_kwargs
    from scripts.origin_choice import choose

    kwargs = args_to_build_kwargs(
        None,
        forest_height=3,
        batch_size=8,
        rounds=2,
        use_greedy=True,
        use_git_sha=False,
    )
    kwargs.update(output_json=None, verbose=False)
    invalid = '{"displacements":[],"selected":[[999999,0]],"literals":[]}'
    with TemporaryDirectory() as directory:
        sentinel = Path(directory) / "error.json"
        os.environ["SCHEDULER_EXPORT_ON_ERROR_PATH"] = str(sentinel)
        os.environ.pop("SCHEDULER_NO_EXPORT_ON_ERROR", None)
        sentinel.write_text("sentinel")
        _, _, receipt = choose(scheduler_rs.build_tick_tock_kernel_ssa, kwargs, invalid)
        assert receipt["selected"] == "original" and "candidate_error" in receipt
        assert sentinel.read_text() == "sentinel"
        for use_cpsat in (False, True):
            for speculative in (True, False):
                try:
                    scheduler_rs.build_tick_tock_kernel_ssa(
                        **{
                            **kwargs,
                            "use_cpsat": use_cpsat,
                            "origin_certificate_json": invalid,
                            "origin_speculative": speculative,
                        }
                    )
                except RuntimeError:
                    pass
                else:
                    raise AssertionError("invalid certificate was accepted")
                assert (sentinel.read_text() == "sentinel") == speculative
                sentinel.write_text("sentinel")
        source = Path(directory) / "source.json"
        scheduler_rs.build_tick_tock_kernel_ssa(**{**kwargs, "emit_only": True, "output_json": str(source)})
        ops = json.loads(source.read_text())["ssa_ops"]
        certificate = json.dumps(
            {
                "displacements": [
                    [op["id"], [0] * (8 if op["dest"].endswith("_v") else 1)]
                    for op in ops
                    if op.get("dest") is not None
                ],
                "selected": [],
                "literals": [],
            }
        )
        model = Path(directory) / "baseline.pb"
        models = Path(directory) / "models"
        os.environ.update(CPSAT_EXPORT_MODEL=str(model), CPSAT_EXPORT_MODEL_DIR=str(models))
        config = {
            **kwargs,
            "use_cpsat": True,
            "origin_certificate_json": certificate,
            "cpsat_tuning_json": '{"workers":1}',
            "cpsat_deterministic_time": 0.1,
        }
        report = Path(directory) / "window.json"
        report.write_text("ordinary report")
        spec = Path(directory) / "window-spec.json"
        spec.write_text(json.dumps({"output": str(report)}))
        os.environ["CPSAT_WINDOW_PROBE"] = str(spec)
        try:
            scheduler_rs.build_tick_tock_kernel_ssa(**config, origin_speculative=True)
        except ValueError as error:
            assert "window probe" in str(error)
        else:
            raise AssertionError("expected speculative window refusal")
        assert report.read_text() == "ordinary report"
        del os.environ["CPSAT_WINDOW_PROBE"]
        model.write_bytes(b"original")
        for speculative in (True, False):
            os.environ["CPSAT_EXPORT_ONLY"] = "1"
            try:
                scheduler_rs.build_tick_tock_kernel_ssa(**config, origin_speculative=speculative)
            except (RuntimeError, ValueError) as error:
                assert ("model-only export" if speculative else "export-only") in str(error), error
            else:
                raise AssertionError("expected export-only termination")
            assert (model.read_bytes() == b"original") == speculative
        del os.environ["CPSAT_EXPORT_ONLY"]
        model.write_bytes(b"original")
        for speculative in (True, False):
            scheduler_rs.build_tick_tock_kernel_ssa(**config, origin_speculative=speculative)
            assert (model.read_bytes() == b"original") == speculative
            assert bool(list(models.glob("*.pb"))) != speculative


def test_speculative_failure_preserves_existing_error_file():
    root = str(Path(__file__).resolve().parents[1])
    subprocess.run(
        [sys.executable, __file__],
        check=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, (root, os.environ.get("PYTHONPATH"))))},
    )


if __name__ == "__main__":
    exercise()
