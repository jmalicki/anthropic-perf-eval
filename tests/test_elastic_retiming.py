"""Run pip OR-Tools checks outside the native scheduler process."""

from pathlib import Path
import subprocess
import sys


def test_elastic_retiming_in_child_pytest():
    cases = Path(__file__).with_name("elastic_retiming_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)], check=True)
