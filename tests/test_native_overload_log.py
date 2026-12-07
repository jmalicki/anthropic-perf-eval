"""Check callback-fragment parsing in a child, isolating OR-Tools from pytest."""

from pathlib import Path
import subprocess
import sys


def test_log_events_without_trailing_newlines():
    root = Path(__file__).resolve().parents[1]
    program = """
import sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path[:0] = [str(root / 'packages/cpsat_lab'), str(root / 'docs/research/native-proof-strength')]
from overload_flag_ablation import summarize_log
result = summarize_log(['Initial (model_fingerprint: 0xab12)', '#kCumulative: 5', "Starting subsolver 'main' search"])
assert result['fingerprints'] == ['0xab12']
assert result['cumulative_log_lines'] == ['#kCumulative: 5']
assert result['search_phases'] == ["Starting subsolver 'main' search"]
"""
    subprocess.run([sys.executable, "-c", program, str(root)], cwd=root, check=True)
