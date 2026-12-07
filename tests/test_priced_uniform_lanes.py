"""Run Python OR-Tools in its own subprocess."""

from pathlib import Path
import subprocess
import sys


def test_priced_uniform_lane_cases():
    path = Path(__file__).with_name("priced_uniform_lane_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-q", str(path)], check=True)
