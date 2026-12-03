"""Load the Python OR-Tools bindings outside the native scheduler test process."""

from pathlib import Path
import subprocess
import sys


def test_priced_port_materialization_cases():
    cases = Path(__file__).with_name("priced_port_materialization_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-q", str(cases)], check=True)
