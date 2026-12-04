"""Check the source-to-projection Boolean variable and guard mapping."""

from pathlib import Path
import subprocess
import sys


def test_native_startup_choices():
    path = Path(__file__).resolve().parents[1] / "docs/research/native-proof-strength/check_startup_choices.py"
    subprocess.run([sys.executable, str(path)], check=True)
