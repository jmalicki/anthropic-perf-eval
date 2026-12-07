"""Keep native pip OR-Tools separate from the scheduler test process."""

from pathlib import Path
import subprocess
import sys


def test_scratch_cut_rank_cases():
    cases = Path(__file__).with_name("scratch_cut_rank_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)], check=True)
