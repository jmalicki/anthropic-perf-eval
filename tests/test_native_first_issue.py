"""Run the initial-issue proof checks away from the Rust OR-Tools extension."""

from pathlib import Path
import subprocess
import sys


def test_first_issue_proofs():
    cases = Path(__file__).with_name("native_first_issue_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)], check=True)
