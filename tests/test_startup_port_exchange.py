"""Keep Python OR-Tools imports isolated from the Rust-linked test process."""

from pathlib import Path
import subprocess
import sys


def test_startup_exchange_cases():
    cases = Path(__file__).with_name("startup_exchange_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-q", str(cases)], check=True)
