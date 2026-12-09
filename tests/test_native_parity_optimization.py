"""Check both recorded parity model identities without launching a solve."""

from pathlib import Path
from hashlib import sha256
import subprocess
import sys

import pytest

# Replays archived research inputs (docs/research); deep tier (CLAUDE.md, test tiers).
pytestmark = pytest.mark.deep


def test_parity_optimization_identities():
    root = Path(__file__).resolve().parents[1]
    script = root / "docs/research/native-proof-strength/parity_optimization.py"
    result = subprocess.run(
        [sys.executable, str(script), "--check"], cwd=root, capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "763b9ad11ac470e012e200cb4a6cae9e54a42a7d3501385ebd13e2bc8fce4878" in result.stdout
    assert "71ecfa5991d51212cf945bdba54201a2e29c2299ff124a748e9aa086dc4128b6" in result.stdout
    expected = {
        "baseline": "9db000ed7f526b11ae9aa5794f7c8d351f00d31b76db3ae6fbccf1457ca91ce3",
        "lifted": "1fb64430927c2ed302e9e255c77a6963bc3a771581213ff56f663d6db77aaaad",
    }
    for arm, digest in expected.items():
        path = root / f"docs/research/native-proof-strength/parity-optimization-{arm}.json"
        assert sha256(path.read_bytes()).hexdigest() == digest
