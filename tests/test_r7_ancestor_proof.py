"""Keep the reduced implementation choice solvable to a certified optimum."""

import json
import os
from pathlib import Path
import subprocess
import sys


def test_cold_ancestor_choice_closes_the_gap():
    root = Path(__file__).resolve().parents[1]
    study = root / "docs/research/r7-sibling-carrier"
    source = root / "docs/research/interleaved-pooled-retiming/dual16-887.json.gz"
    output = subprocess.check_output(
        [sys.executable, str(study / "proof_gap.py"), str(source)],
        cwd=root,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(map(str, (root, root / "packages/cpsat_lab")))},
        text=True,
    )
    report = json.loads(output)
    known = json.loads((study / "ancestor-receipt.json").read_text())["arms"]
    for mode in ("address", "ancestor"):
        assert known[mode]["status"] == "OPTIMAL"
        assert report["proof"][mode]["intermediate_joins"]["floor"] == known[mode]["objective"]
    opened = report["strengthened_open"]
    assert opened["status"] == "OPTIMAL"
    assert opened["bound"] == opened["objective"] == min(known[m]["objective"] for m in ("address", "ancestor"))
