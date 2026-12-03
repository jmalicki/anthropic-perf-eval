"""Run native pip OR-Tools in a process separate from scheduler_rs."""

from pathlib import Path
import subprocess
import sys


def test_cpsat_incumbent_neighborhood_cases():
    cases = Path(__file__).with_name("cpsat_incumbent_neighborhood_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-q", str(cases)], check=True)
