"""Export the exact compact-child direct-arm native study source."""

import argparse
from hashlib import sha256
import os
from pathlib import Path
import runpy

from generate_ssa_kernel import save_kernel_to_json

TAPE = "cb397d1f149313ec4d13ac9afc0515e680edbe91f8919c035963e5a8f04a56b9"
SSA = "e494d327fd01caf7bd3d3ab74fb10f48de49c331e6ea961f6ef68d9b32e77a57"
MODEL = "7d2f4c5744f1cd86799472967b648f412ed5504719a60c600ab6bbd123ad68ea"


class CaptureBuildOptions(Exception):
    def __init__(self, options):
        self.options = options


def capture(**kwargs):
    raise CaptureBuildOptions(kwargs)


def pinned(path, digest):
    actual = sha256(path.read_bytes()).hexdigest()
    if actual != digest:
        raise ValueError(f"{path.name} SHA-256 {actual} differs from the measured source {digest}")


INTEGRATED = (
    "e904998a547658637248b08c80a74f883b54a6ae1ae3d03aec603eef3d982c38",
    "e89f0d228bd0eb045695b7b45af9fb115f725246b5062f9a1c4328207fdba94e",
    "458e51111dbe00cf1751ac26a7248f409024e911afcae7ed31b21d858f0ea8eb",
)


def export(out, digests=(TAPE, SSA, MODEL)):
    tape_digest, ssa_digest, model_digest = digests
    # Use the existing fixture builder so the producer choices remain identical.
    entry = runpy.run_path("docs/research/compact-child-record/build.py")["build"]
    compiler = entry.__globals__["build_kernel_with_args"]
    entry.__globals__["build_kernel_with_args"] = capture
    try:
        entry(out, True)
    except CaptureBuildOptions as caught:
        options = caught.options
    else:
        raise ValueError("expected the compact study to invoke its normal compiler")
    finally:
        entry.__globals__["build_kernel_with_args"] = compiler

    tape, _ = compiler(**options)
    kernel = out / "source.json"
    save_kernel_to_json(tape, kernel, 10, 256, 16, 123, memory_contract="graded")
    pinned(kernel, tape_digest)
    pinned(Path(options.pop("output_json")), ssa_digest)
    options.update(
        use_greedy=False,
        scratch_constraint=True,
        cpsat_workers=1,
        cpsat_greedy_bounds="policy-only",
        cpsat_split_shift_hint=True,
        cpsat_greedy_alap_slack="none",
        cpsat_objective="makespan",
        cpsat_deterministic_time=2.0,
        cpsat_time_limit=180.0,
    )
    model = out / "open.pb"
    if model.exists():
        raise FileExistsError(model)
    os.environ["CPSAT_EXPORT_ONLY"] = "1"
    os.environ["CPSAT_EXPORT_MODEL"] = str(model)
    os.environ["SCHEDULER_EXPORT_ON_ERROR_PATH"] = str(out / "export-only.ssa.json")
    try:
        compiler(output_json=str(out / "scheduled.ssa.json"), **options)
    except RuntimeError as error:
        if "export-only: model written without solving" not in str(error):
            raise
    pinned(model, model_digest)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--integrated", action="store_true", help="verify the wider forced-mux compiler source")
    a = p.parse_args()
    export(a.out.resolve(), INTEGRATED if a.integrated else (TAPE, SSA, MODEL))
