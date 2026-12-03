"""Keep pip OR-Tools isolated from the scheduler_rs pytest process."""

from pathlib import Path
import subprocess
import sys


def test_physical_operand_sharing_cases():
    cases = Path(__file__).with_name("physical_operand_sharing_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-q", str(cases)], check=True)
