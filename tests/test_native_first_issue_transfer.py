"""Isolate Python OR-Tools from the native scheduler extension."""

from pathlib import Path
import subprocess
import sys


def test_native_first_issue_transfer():
    cases = Path(__file__).with_name("native_first_issue_transfer_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)], check=True)
