"""Run the native OR-Tools projection in a process isolated from scheduler_rs."""

from pathlib import Path
import subprocess
import sys


def test_native_prefix_certificate():
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "tests/native_prefix_certificate_cases.py"],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
    )
