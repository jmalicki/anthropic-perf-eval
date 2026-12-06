"""Exercise the storage decision against an independent small exhaustive allocator."""

import os
from pathlib import Path
import subprocess
import sys


def test_optional_retention_and_relocation():
    # Keep the native OR-Tools runtime separate from pytest's scheduler_rs imports.
    subprocess.run(
        [sys.executable, str(Path(__file__).with_name("retained_payload_cases.py"))],
        check=True,
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join([str(Path(__file__).resolve().parents[1]), os.environ.get("PYTHONPATH", "")]),
        },
    )
