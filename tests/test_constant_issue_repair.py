"""Keep pip OR-Tools isolated from the native scheduler."""

from pathlib import Path
import subprocess
import sys


def test_constant_issue_repair_in_child_pytest():
    cases = [Path(__file__).with_name(f"constant_issue_{task}_cases.py") for task in ("repair", "search")]
    subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-q", *map(str, cases)], check=True)
