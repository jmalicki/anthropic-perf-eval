"""Output safety for the reduced CP-SAT Lab study commands."""

import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
STUDY = ROOT / "docs/research/cpsat-lab-reduced"
MODEL = STUDY / "native-model.pb.gz"


def run(script, *args):
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join((str(ROOT / "packages/cpsat_lab"), str(ROOT)))
    return subprocess.run(
        [sys.executable, str(STUDY / script), *map(str, args)], cwd=ROOT, env=env, capture_output=True
    )


@pytest.mark.parametrize("script", ["experiment.py", "decision.py"])
def test_existing_output_directory_and_input_are_untouched(tmp_path, script):
    source = tmp_path / "input.pb.gz"
    source.write_bytes(MODEL.read_bytes())
    output = tmp_path / "used"
    output.mkdir()
    names = (
        "candidate.pb",
        "profile.json",
        "domains.json.gz",
        "decision.json",
        "baseline.solution.json",
        "candidate.solution.json",
    )
    for name in names:
        (output / name).write_bytes(b"sentinel")
    args = (source, output) if script == "experiment.py" else (source, source, output)
    result = run(script, *args)
    assert result.returncode != 0
    assert b"new directory" in result.stderr
    assert source.read_bytes() == MODEL.read_bytes()
    assert {p.name: p.read_bytes() for p in output.iterdir()} == {name: b"sentinel" for name in names}


@pytest.mark.parametrize("script", ["experiment.py", "decision.py"])
def test_output_cannot_alias_input_or_dangling_symlink(tmp_path, script):
    source = tmp_path / "input.pb.gz"
    source.write_bytes(MODEL.read_bytes())
    dangling = tmp_path / "dangling"
    dangling.symlink_to(tmp_path / "absent", target_is_directory=True)
    for output in (source, dangling):
        args = (source, output) if script == "experiment.py" else (source, source, output)
        result = run(script, *args)
        assert result.returncode != 0
        assert b"new directory" in result.stderr
        assert source.read_bytes() == MODEL.read_bytes()
        assert dangling.is_symlink() and not dangling.exists()
