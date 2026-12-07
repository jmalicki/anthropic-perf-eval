"""Keep pip OR-Tools isolated from the native scheduler."""

from pathlib import Path
import subprocess
import sys


def test_terminal_two_hop_cases_in_child_pytest():
    cases = Path(__file__).with_name("terminal_two_hop_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)], check=True)
