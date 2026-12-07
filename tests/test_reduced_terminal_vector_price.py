"""Check compiler store roles without loading OR-Tools into pytest."""

from pathlib import Path
import subprocess
import sys


def test_source_roles_and_residual_domain():
    root = Path(__file__).resolve().parents[1]
    program = """
import sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path[:0] = [str(root / 'packages/cpsat_lab'), str(root / 'docs/research/native-proof-strength')]
from reduced_terminal_vector_price import build
_, _, _, audit = build()
assert audit['store_owners'] == ['c207', 'c208', 'c209', 'c210']
assert audit['short_shift_names'] == ['shift_200', 'shift_202', 'shift_204', 'shift_206']
assert audit['vector_issues'] == 12 and audit['alu_lanes'] == 96
assert audit['ancestry_paths'] == 128 and audit['capacity_role_cases'] == 1008
assert audit['terminal_rhs'] == 186 and audit['unrestricted_residual_interval'] == [108, 1368]
"""
    subprocess.run([sys.executable, "-c", program, str(root)], cwd=root, check=True)
