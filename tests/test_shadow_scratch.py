"""Run clock recovery and scratch allocation outside the native pytest runtime."""

from pathlib import Path
import subprocess
import sys


def test_shadow_scratch_cases():
    cases = Path(__file__).with_name("shadow_scratch_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-q", str(cases)], check=True)
