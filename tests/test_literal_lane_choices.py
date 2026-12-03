"""Run the pip OR-Tools literal-lane tests apart from scheduler_rs."""

from pathlib import Path
import subprocess
import sys


def test_literal_lane_choices_cases():
    cases = Path(__file__).with_name("literal_lane_choices_cases.py")
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(cases)],
        cwd=cases.parent.parent,
        check=True,
    )
