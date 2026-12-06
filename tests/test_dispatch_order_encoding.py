"""Keep the order-encoding solver in its own OR-Tools process."""

from pathlib import Path
import subprocess
import sys


def test_dispatch_order_encoding():
    cases = Path(__file__).with_name("dispatch_order_encoding_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)], check=True)
