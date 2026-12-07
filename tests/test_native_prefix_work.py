"""Run the prefix-accounting checks in an isolated CP-SAT test process."""

from pathlib import Path
import subprocess
import sys


def test_prefix_work():
    script = Path(__file__).resolve().parents[1] / "docs/research/native-proof-strength/check_prefix_work.py"
    subprocess.run([sys.executable, str(script)], check=True)
