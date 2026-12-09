"""The source projection must reproduce without invoking a solver."""

import hashlib
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.deep  # Replays archived research inputs (docs/research); deep tier (CLAUDE.md, test tiers).
def test_s907_compact_model_identity(tmp_path):
    root = Path(__file__).resolve().parents[1]
    script = root / "docs/research/native-proof-strength/s907_compact_cp.py"
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join((str(root), str(root / "packages/cpsat_lab"), env.get("PYTHONPATH", "")))
    run_dir = tmp_path / "run"
    subprocess.run([sys.executable, str(script), "--export", str(run_dir)], cwd=root, env=env, check=True)
    digest = hashlib.sha256((run_dir / "model.pb").read_bytes()).hexdigest()
    assert digest == "625c454a329f0691666bba63bdcdcde5207d03598039ca9d48866d8a450eb348"


def test_rejects_reused_output_and_invalid_budgets(tmp_path):
    root = Path(__file__).resolve().parents[1]
    study = root / "docs/research/native-proof-strength"
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join((str(root), str(root / "packages/cpsat_lab")))
    output = tmp_path / "existing"
    output.mkdir()
    sentinel = output / "dates.json"
    sentinel.write_text("unchanged")
    compact = [sys.executable, str(study / "s907_compact_cp.py")]
    extension = [sys.executable, str(study / "s907_compact_extend.py"), str(sentinel)]
    for budget in ("nan", "inf", "0", "-1"):
        for command in (compact, extension):
            extra = (
                ["--export", str(tmp_path / "new")]
                if command is compact
                else ["--out", str(tmp_path / "new"), "--dates-sha256", "x"]
            )
            result = subprocess.run(command + extra + ["--dtime", budget], cwd=root, env=env, capture_output=True)
            assert result.returncode != 0 and b"finite and positive" in result.stderr
    result = subprocess.run(compact + ["--export", str(output)], cwd=root, env=env, capture_output=True)
    assert result.returncode != 0
    assert sentinel.read_text() == "unchanged"
    result = subprocess.run(
        extension + ["--out", str(output), "--dates-sha256", hashlib.sha256(sentinel.read_bytes()).hexdigest()],
        cwd=root,
        env=env,
        capture_output=True,
    )
    assert result.returncode != 0 and b"aliases output" in result.stderr
    assert sentinel.read_text() == "unchanged"
    other_dates = tmp_path / "dates.json"
    other_dates.write_text("{}")
    result = subprocess.run(
        [
            sys.executable,
            str(study / "s907_compact_extend.py"),
            str(other_dates),
            "--out",
            str(output),
            "--dates-sha256",
            hashlib.sha256(other_dates.read_bytes()).hexdigest(),
        ],
        cwd=root,
        env=env,
        capture_output=True,
    )
    assert result.returncode != 0
    assert sentinel.read_text() == "unchanged"
    result = subprocess.run(
        extension + ["--out", str(tmp_path / "new"), "--dates-sha256", "bad"],
        cwd=root,
        env=env,
        capture_output=True,
    )
    assert result.returncode != 0 and b"dates digest mismatch" in result.stderr
    assert not (tmp_path / "new").exists()
