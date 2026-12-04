"""Run physical affine checks outside the native scheduler process."""

from pathlib import Path
import subprocess
import sys


def test_physical_affine_windows_in_child_pytest():
    cases = Path(__file__).with_name("physical_affine_windows_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)], check=True)
