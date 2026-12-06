"""Run native fork/join export checks in an isolated OR-Tools process."""

import os
from pathlib import Path
import subprocess
import sys

import pytest


def run_case(case):
    root = Path(__file__).resolve().parents[1]
    paths = [root / "docs/research/native-proof-strength", root / "packages/cpsat_lab", root]
    cases = Path(__file__).with_name("native_fork_join_export_cases.py")
    subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "addopts=", "-q", f"{cases}::{case}"],
        cwd=root,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(map(str, paths))},
        check=True,
    )


def test_absent_motif_export():
    run_case("test_absent_motif_export")


@pytest.mark.deep
def test_full_native_motif_export():
    run_case("test_full_native_motif_export")
