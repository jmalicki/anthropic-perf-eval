"""Reduced hash-boundary fragment (scripts/research/hash_tail_fragment.py, docs/research/hash-tail-fold.md):
folding C5 into the hash tail before its last XOR (R28) saves one cycle when the drain is
latency-bound. Each lowering's DAG is scheduled by CP-SAT, proved optimal by its bound, and
executed on the frozen simulator against myhash."""

import json
import os
import subprocess
import sys

import pytest


@pytest.mark.deep  # runs a (tiny) CP-SAT solve: deep tier per CLAUDE.md
def test_fragment_saves_a_cycle_when_latency_bound():
    # Python OR-Tools and the native extension must not share a process: run it in its own.
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.research.hash_tail_fragment",
            "--groups",
            "2",
            "--stagger",
            "1",
            "--cases",
            "8",
            "--json",
        ],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    (rec,) = json.loads(out)
    for lowering in ("restore-after", "fold-before"):
        assert rec[lowering]["proved_optimal"]
    assert rec["fold-before"]["valu"] == rec["restore-after"]["valu"]
    assert rec["saved"] == 1
