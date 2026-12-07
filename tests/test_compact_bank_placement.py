"""Run the temporary-bank CP-SAT cases outside the shared pytest process."""

from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.deep
def test_compact_bank_placement():
    cases = Path(__file__).resolve().parents[1] / "docs/research/compact-four-cursors/bank_placement_cases.py"
    subprocess.run([sys.executable, "-m", "pytest", "-q", str(cases)], check=True)
