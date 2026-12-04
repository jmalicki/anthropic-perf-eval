"""Run startup packing tests outside the native scheduler process."""

from pathlib import Path
import subprocess
import sys


def test_early_header_lane_packing_in_child_pytest():
    cases = Path(__file__).with_name("early_header_lane_packing_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)], check=True)
