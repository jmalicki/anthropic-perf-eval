"""Keep pip OR-Tools isolated from the native scheduler."""

from pathlib import Path
import subprocess
import sys


def test_retiming_bucket_search_in_child_pytest():
    cases = Path(__file__).with_name("retiming_bucket_search_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)], check=True)
