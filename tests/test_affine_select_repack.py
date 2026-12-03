"""Run the affine repacker tests beside the pip OR-Tools bindings in a child only."""

from pathlib import Path
import subprocess
import sys


def test_affine_select_repack_cases():
    cases = Path(__file__).with_name("affine_select_repack_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-q", str(cases)], check=True)
