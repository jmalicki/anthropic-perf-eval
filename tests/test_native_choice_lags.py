"""Exercise the source-derived optional-work cuts on finite domains."""

from pathlib import Path
import subprocess
import sys


def test_native_choice_lags():
    check = Path(__file__).resolve().parents[1] / "docs/research/native-proof-strength/check_choice_lags.py"
    subprocess.run([sys.executable, str(check)], check=True)
