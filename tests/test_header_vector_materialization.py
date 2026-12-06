"""Run the Python OR-Tools model separately from the native scheduler."""

from pathlib import Path
import subprocess
import sys


def test_header_vector_cases():
    cases = Path(__file__).with_name("header_vector_materialization_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)], check=True)
