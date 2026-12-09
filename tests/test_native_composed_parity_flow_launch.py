"""Rebuild the composed optimization inputs and check the preserved receipts."""

from hashlib import sha256
from pathlib import Path
import subprocess
import sys

import pytest

# Replays archived research inputs (docs/research); deep tier (CLAUDE.md, test tiers).
pytestmark = pytest.mark.deep


def test_composed_parity_flow_launch_identity():
    root = Path(__file__).resolve().parents[1]
    folder = root / "docs/research/native-proof-strength"
    script = folder / "composed_parity_flow_launch.py"
    result = subprocess.run(
        [sys.executable, str(script), "--check"], cwd=root, capture_output=True, text=True, timeout=180
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "e79867d5763cb679290e463c065ef67571279066de2100f6bba57230a956446c" in result.stdout
    expected = {
        "manifest.json": "d0c9c46303546cca9cd660e482730fc4de8bc516112f1625373c7683b28913e5",
        "result.json": "b534bad4a70e2401d0a41285e5f48fc90803ea2b728bb043aef67442f8b92970",
        "events.jsonl": "7e076f77b320f84d2f4a132fa4a52238a95c2497f2a4ae3f2f74b23e4df3230e",
    }
    for suffix, digest in expected.items():
        assert sha256((folder / f"composed-parity-flow-launch-{suffix}").read_bytes()).hexdigest() == digest
