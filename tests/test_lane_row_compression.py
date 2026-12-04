"""Run protobuf model projection tests in their own pytest process."""

from pathlib import Path
import subprocess
import sys


def test_lane_row_compression_cases():
    cases = Path(__file__).with_name("lane_row_compression_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-q", str(cases)], check=True)
