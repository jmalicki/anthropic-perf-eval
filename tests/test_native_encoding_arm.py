"""Keep the isolated native hint proposal CLI regression in the compiler suite."""

import os
from pathlib import Path
import subprocess
import sys


def test_requested_encoding_arm():
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, (str(root), os.getenv("PYTHONPATH"))))}
    subprocess.run(
        [sys.executable, str(root / "docs/research/native-incumbent-repair/encoding_arm_cases.py")],
        env=env,
        check=True,
    )
