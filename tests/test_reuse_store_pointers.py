"""Keep Python OR-Tools imports isolated from the native scheduler extension."""

from pathlib import Path
import subprocess
import sys


def test_store_pointer_cases():
    cases = Path(__file__).with_name("reuse_store_pointers_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-q", str(cases)], check=True)
