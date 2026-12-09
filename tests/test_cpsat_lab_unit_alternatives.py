"""Run the CP-SAT Lab unit-alternative cases, which pytest does not collect from packages/."""

import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def test_unit_alternative_cases():
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join((str(ROOT / "packages/cpsat_lab"), env.get("PYTHONPATH", "")))
    subprocess.run(
        [sys.executable, "-m", "unittest", "-v", "unit_alternative_cases"],
        cwd=ROOT / "packages/cpsat_lab/tests",
        env=env,
        check=True,
    )
