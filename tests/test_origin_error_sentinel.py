"""Exercise diagnostic-file isolation in a child process with the native extension."""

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


def test_speculative_failure_preserves_existing_error_file():
    root = str(Path(__file__).resolve().parents[1])
    subprocess.run([sys.executable, __file__], check=True, env={**os.environ, "PYTHONPATH": root})


if __name__ == "__main__":
    exercise()
