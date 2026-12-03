"""Exercise GLOP and the integer checker outside the native pytest process."""

from pathlib import Path
import subprocess
import sys


def test_sparse_price_discovery_in_child_pytest():
    cases = Path(__file__).with_name("discover_retiming_prices_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)], check=True)
