"""Keep the CP-SAT native library in a child process."""

import os
from pathlib import Path
import subprocess
import sys


def test_guarded_endpoint_cases():
    root = Path(__file__).resolve().parents[1]
    paths = [root / "packages/cpsat_lab", root / "docs/research/native-proof-strength", root]
    env = os.environ | {"PYTHONPATH": os.pathsep.join(map(str, paths))}
    subprocess.run(
        [sys.executable, str(Path(__file__).with_name("guarded_endpoint_cases.py"))], cwd=root, env=env, check=True
    )
