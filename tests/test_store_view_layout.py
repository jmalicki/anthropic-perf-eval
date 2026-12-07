"""Run the store-view reallocation cases outside the native scheduler process."""

import subprocess
import sys
from pathlib import Path


def test_store_view_layout_cases():
    cases = Path(__file__).with_name("store_view_layout_cases.py").resolve()
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(cases)],
        cwd=cases.parents[1],
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
