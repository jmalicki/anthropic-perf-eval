"""Check an optional fifth successor and exclusive matched boundaries in an isolated native process."""

from pathlib import Path
import subprocess
import sys


def test_optional_successor_and_boundary_service():
    subprocess.run([sys.executable, str(Path(__file__).with_name("native_interior_transfer_cases.py"))], check=True)
