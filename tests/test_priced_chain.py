"""Runs tests/priced_chain_cases.py in a child pytest.

The priced chain (scripts/research/priced_chain.py) and the passes it drives import the pip OR-Tools
package, which cannot share a process with scheduler_rs (tests/test_no_toplevel_ortools.py), so
their cases run in a separate interpreter (the pattern of tests/test_count_bounds.py).
"""

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def test_priced_chain_cases_in_a_child_process():
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(HERE / "priced_chain_cases.py"), "-q", "-rA", "-p", "no:cacheprovider"],
        cwd=HERE.parent,
        capture_output=True,
        text=True,
        timeout=1200,
    )
    print(result.stdout[-20000:])
    assert result.returncode == 0, result.stdout[-5000:] + result.stderr[-5000:]
