"""Check weighted path compression and strict startup replay inputs in isolation."""

import os
from pathlib import Path
import subprocess
import sys


def test_compressed_active_path_and_integer_startup_replay():
    root = Path(__file__).resolve().parents[1]
    driver = root / "docs/research/native-proof-strength/fixed_donor_startup.py"
    env_paths = [str(root), str(driver.parent), str(root / "docs/research/native-boundary-transfer")]
    program = """
import sys
sys.path[:0] = sys.argv[1:]
import importlib.util
from pathlib import Path
spec = importlib.util.spec_from_file_location("boundary_replay", Path(sys.argv[-1]) / "study.py")
boundary = importlib.util.module_from_spec(spec)
spec.loader.exec_module(boundary)
active_edges = boundary.active_edges
from fixed_donor_startup import check
from ortools.sat.python import cp_model
# 0 -> 1 -> 2 traverses an intermediary; reaching active 2 stops that path.
# The directly linked 0 -> 2 lag is weaker than the path via clock 1.
bounds = [0, 0, 2, 3, 0, 0, -2, -3]
edges = {1: {(0, 0)}, 2: {(0, 1), (1, 2)}, 3: {(2, 1)}}
assert set(active_edges(4, bounds, edges, {0, 2, 3})) == {(0, 2, 2), (2, 3, 1)}
model=cp_model.CpModel()
model.new_bool_var("test")
check(model, [1])
for bad in (True, 1.0):
    try:
        check(model,[bad])
    except ValueError:
        pass
    else:
        raise AssertionError("noninteger startup assignment accepted")
"""
    subprocess.run([sys.executable, "-c", program, *env_paths], check=True)
    for value in ("inf", "nan", "-1", "0"):
        result = subprocess.run(
            [sys.executable, str(driver), "--source", "missing.pb", "--budget", value],
            cwd=root,
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONPATH": str(root)},
        )
        assert result.returncode == 2 and "positive finite deterministic budget" in result.stderr
