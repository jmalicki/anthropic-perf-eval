"""Keep the binary max-flow backend out of the native scheduler test process."""

from pathlib import Path
import subprocess
import sys


def test_retiming_price_certificate_cases():
    cases = Path(__file__).with_name("retiming_price_certificate_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)], check=True)
