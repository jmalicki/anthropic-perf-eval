"""Runs every packages/cpsat_lab/tests/*_cases.py in one child pytest.

The cases import the pip OR-Tools Python solver and `cpsat_lab` (not installed in the project
venv), so they run in their own process with packages/cpsat_lab on PYTHONPATH, outside the
scheduler_rs pytest process. One child for all files pays the import cost once. The models are
tiny (the whole directory takes seconds), so the test stays in the shallow tier.

Files are found by glob, so a new cases file runs without editing anything.
tests/test_suite_coverage.py fails on a file under packages/ that the glob would miss.
"""

import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
CASES_DIR = ROOT / "packages/cpsat_lab/tests"


def test_cpsat_lab_cases(tmp_path):
    files = sorted(CASES_DIR.glob("*_cases.py"))
    assert files, f"no cases files in {CASES_DIR}"
    report = tmp_path / "cases.xml"
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join((str(ROOT / "packages/cpsat_lab"), str(ROOT)))
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={report}", *map(str, files)],
        cwd=ROOT,
        env=env,
        check=True,
    )
    # A file that collects no test (or only skipped ones) does not fail the child run by itself.
    ran = [
        case.get("classname", "").split(".")
        for case in ET.parse(report).getroot().iter("testcase")
        if case.find("skipped") is None
    ]
    silent = [f.name for f in files if not any(f.stem in parts for parts in ran)]
    assert not silent, f"cases files that ran no test: {silent}"
