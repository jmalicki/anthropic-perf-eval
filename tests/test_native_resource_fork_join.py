"""Run the native resource-fork checks in an isolated OR-Tools process."""

from pathlib import Path
import subprocess
import sys


def test_native_resource_fork_join():
    cases = Path(__file__).with_name("native_resource_fork_join_cases.py")
    subprocess.run([sys.executable, str(cases)], check=True)
