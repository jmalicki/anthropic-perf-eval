"""Run the Python OR-Tools suite outside the native-extension test process."""

from pathlib import Path
import subprocess
import sys


def test_inverse_affine_flow_cases():
    suite = Path(__file__).with_name("inverse_affine_flow_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-q", str(suite)], check=True)
