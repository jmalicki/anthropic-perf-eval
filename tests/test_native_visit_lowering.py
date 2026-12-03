"""Run the solver-backed native visit cases in a separate Python process."""

from pathlib import Path
import subprocess
import sys


def test_native_visit_lowering_cases():
    cases = Path(__file__).with_name("native_visit_lowering_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-q", str(cases)], check=True)
