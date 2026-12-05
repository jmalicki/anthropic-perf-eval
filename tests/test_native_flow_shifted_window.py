"""Run native FLOW receipt checks with pip OR-Tools isolated from scheduler_rs."""

from pathlib import Path
import subprocess
import sys


def test_native_flow_shifted_window_receipts():
    cases = Path(__file__).with_name("native_flow_shifted_window_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)], check=True)
