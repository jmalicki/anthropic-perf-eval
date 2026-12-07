"""Exercise the native calendar reader in an isolated OR-Tools process."""

import os
from pathlib import Path
import subprocess
import sys


def test_calendar_provenance():
    root = Path(__file__).resolve().parents[1]
    strength = root / "docs/research/native-proof-strength"
    cases = root / "docs/research/native-order-antecedents/calendar_cases.py"
    subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "addopts=", "-q", str(cases)],
        cwd=root,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(map(str, (strength, root)))},
        check=True,
    )
