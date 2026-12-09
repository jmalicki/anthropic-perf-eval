"""Check that a replaced seed cannot change the reverse CLI's reported digest."""

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

# Replays archived research inputs (docs/research); deep tier (CLAUDE.md, test tiers).
pytestmark = pytest.mark.deep

ROOT = Path(__file__).resolve().parents[1]
STUDY = ROOT / "docs/research/native-suffix-projection"
SOURCE = ROOT / "docs/research/native-proof-strength/native-control.pb.gz"

MUTATE_AFTER_FIRST_READ = """
from pathlib import Path
import runpy
import sys

script, seed_path, *args = sys.argv[1:]
seed = Path(seed_path)
original_read = Path.read_bytes
reads = []

def read_and_replace(path):
    data = original_read(path)
    if path == seed:
        reads.append(data)
        seed.write_bytes(b"{}")
    return data

Path.read_bytes = read_and_replace
sys.argv = [script, *args]
runpy.run_path(script, run_name="__main__")
assert len(reads) == 1
"""


@pytest.mark.parametrize("arm", [("--direct-seed",), ("--budget", "0.01")], ids=["direct", "solver"])
def test_reverse_cli_hashes_the_seed_bytes_it_consumed(tmp_path, arm):
    original = (STUDY / "k5-reverse-direct-seed.json").read_bytes()
    seed = tmp_path / "seed.json"
    seed.write_bytes(original)
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            MUTATE_AFTER_FIRST_READ,
            str(STUDY / "k5_reverse.py"),
            str(seed),
            str(SOURCE),
            "--seed-values",
            str(seed),
            *arm,
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
        timeout=180,
    )
    decision = json.loads(completed.stdout.splitlines()[-1])["decision"]
    assert seed.read_bytes() == b"{}"
    assert decision["seed_override_sha256"] == sha256(original).hexdigest()
