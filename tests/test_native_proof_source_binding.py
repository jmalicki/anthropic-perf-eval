"""Run the proof regression in a process isolated from the native scheduler."""

from pathlib import Path
import subprocess
import sys


def test_native_proof_source_binding():
    study = Path(__file__).resolve().parents[1] / "docs/research/native-proof-strength"
    subprocess.run([sys.executable, str(study / "check_source_binding.py")], check=True)
