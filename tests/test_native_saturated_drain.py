"""Run the terminal-store proof tests with pip OR-Tools isolated from scheduler_rs."""

from pathlib import Path
import subprocess
import sys


def test_native_saturated_drain_proofs():
    cases = Path(__file__).with_name("native_saturated_drain_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)], check=True)
