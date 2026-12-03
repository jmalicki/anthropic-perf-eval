"""Run pip OR-Tools tests in a separate process from the native scheduler."""

from pathlib import Path
import subprocess
import sys


def test_one_port_packages_in_child_pytest():
    cases = Path(__file__).with_name("one_port_package_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)], check=True)
