"""Run the donor justification checks outside the native pytest runtime."""

from pathlib import Path
import subprocess
import sys


def test_r8_donor_justify_cases():
    cases = Path(__file__).with_name("r8_donor_justify_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-q", str(cases)], check=True)
