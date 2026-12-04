"""The source projection must reproduce without invoking a solver."""

import hashlib
import os
from pathlib import Path
import subprocess
import sys


def test_s907_compact_model_identity(tmp_path):
    root = Path(__file__).resolve().parents[1]
    script = root / "docs/research/native-proof-strength/s907_compact_cp.py"
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join((str(root), str(root / "packages/cpsat_lab"), env.get("PYTHONPATH", "")))
    subprocess.run([sys.executable, str(script), "--export", str(tmp_path)], cwd=root, env=env, check=True)
    digest = hashlib.sha256((tmp_path / "model.pb").read_bytes()).hexdigest()
    assert digest == "625c454a329f0691666bba63bdcdcde5207d03598039ca9d48866d8a450eb348"
