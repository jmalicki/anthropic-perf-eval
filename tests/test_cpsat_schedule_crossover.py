"""Run crossover tests with OR-Tools isolated from the native scheduler."""

from pathlib import Path
import subprocess
import sys


def test_cpsat_schedule_crossover_cases():
    """The ordinary test process can load scheduler_rs before collecting this file."""
    cases = Path(__file__).with_name("cpsat_schedule_crossover_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)], check=True)
