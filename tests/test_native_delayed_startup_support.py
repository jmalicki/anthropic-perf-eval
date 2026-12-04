"""Keep OR-Tools imports separate from the compiled scheduler."""

from pathlib import Path
import subprocess
import sys


def test_native_delayed_startup_support():
    cases = Path(__file__).with_name("native_delayed_startup_support_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)], check=True)
