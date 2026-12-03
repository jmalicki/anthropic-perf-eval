"""Run CP-SAT and its native graph library in a process separate from scheduler_rs."""

from pathlib import Path
import subprocess
import sys


def test_issue_order_repair_cases():
    cases = Path(__file__).with_name("issue_order_repair_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-q", str(cases)], check=True)
