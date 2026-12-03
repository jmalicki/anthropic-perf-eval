"""Keep native pip OR-Tools out of the scheduler_rs pytest process."""

from pathlib import Path
import subprocess
import sys


def test_constant_splat_calendar_cases():
    cases = Path(__file__).with_name("constant_splat_calendar_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-q", str(cases)], check=True)
