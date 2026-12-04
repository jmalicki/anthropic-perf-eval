"""Keep the Python OR-Tools proof checks outside the native scheduler process."""

from pathlib import Path
import subprocess
import sys


def test_frontier_resource_bounds_in_child_pytest():
    cases = Path(__file__).with_name("frontier_resource_bounds_cases.py")
    subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "addopts=", "-p", "no:cacheprovider", "-q", str(cases)], check=True
    )
