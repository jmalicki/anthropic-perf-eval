"""Check the native selector lift in a child process, without solving."""

from pathlib import Path
import subprocess
import sys


def test_source_groups_and_exact_selector_lift():
    root = Path(__file__).resolve().parents[1]
    program = """
import sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path[:0] = [str(root / 'packages/cpsat_lab'), str(root / 'docs/research/native-proof-strength')]
from reduced_producer_parity import build
_, _, _, audit = build()
assert audit['fanout_histogram'] == {4: 3, 1: 4}
assert audit['selector_cases_checked'] == 65536
assert audit['cost_issue_count'] == 23
assert audit['source_hint_valid']
"""
    subprocess.run([sys.executable, "-c", program, str(root)], cwd=root, check=True)
