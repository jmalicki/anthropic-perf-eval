"""Keep the research pass's transitive pip OR-Tools imports out of the native test process."""

from pathlib import Path
import subprocess
import sys


def test_rename_staging_bank_cases():
    cases = Path(__file__).with_name("rename_staging_bank_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-q", str(cases)], cwd=cases.resolve().parents[1], check=True)
