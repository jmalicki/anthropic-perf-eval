"""Run native service proofs with pip OR-Tools isolated from scheduler_rs."""

from pathlib import Path
import subprocess
import sys


def test_native_global_service_proofs():
    cases = Path(__file__).with_name("native_global_service_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)], check=True)
