"""Run the CP-SAT export regression outside the native scheduler process."""

from pathlib import Path
import subprocess
import sys


def test_export_protects_existing_files_and_links(tmp_path):
    helper = Path(__file__).with_name("resource_lag_export_cases.py")
    subprocess.run([sys.executable, str(helper), str(tmp_path)], check=True)
