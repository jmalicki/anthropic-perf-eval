"""Run native pricing checks with OR-Tools isolated from the scheduler extension."""

from pathlib import Path
import subprocess
import sys


def test_native_priced_service():
    cases = Path(__file__).with_name("native_priced_service_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)], check=True)
