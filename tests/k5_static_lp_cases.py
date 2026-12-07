"""Replay exact K5 LP certificates against the source-bound construction."""

import gzip
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "docs/research/native-k5-startup"


def test_k5_lp_certificates():
    spec = importlib.util.spec_from_file_location("k5_lp_replay", FOLDER / "static_lp.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for width, point, upper in ((6, "254", "254"), (7, None, "314")):
        receipt = json.loads(gzip.decompress((FOLDER / f"static-lp-w{width}.json.gz").read_bytes()))
        result = module.replay(width, receipt)
        assert result["point"] == point and result["upper_bound"] == upper

    for width in (True, 5, 8, "7"):
        with pytest.raises(ValueError, match="expected width 6 or 7"):
            module.replay(width, {})


def test_rejects_replaced_shared_clock_source(monkeypatch):
    spec = importlib.util.spec_from_file_location("k5_lp_replaced_source", FOLDER / "static_lp.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    original = module.study.read_model
    calls = []

    def read(path):
        data = original(path)
        calls.append(path)
        return data if len(calls) == 1 else b"replaced"

    monkeypatch.setattr(module.study, "read_model", read)
    with pytest.raises(ValueError, match="shared-clock source mismatch"):
        module.build(6)


def test_recovery_import_and_limits_under_optimized_python(tmp_path):
    code = """
import importlib.util, sys
sys.path.insert(0, sys.argv[1])
import static_lp
def forbidden(*args): raise RuntimeError('model built during import')
static_lp.build = forbidden
spec = importlib.util.spec_from_file_location('recovery', sys.argv[1] + '/recover_lp_point.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
class Solver:
    def __init__(self, result): self.result, self.called = result, False
    def SetSolverSpecificParametersAsString(self, params):
        self.called = params == 'limits'
        return self.result
good = Solver(True)
module.configure_solver(good, 'limits')
if not good.called: raise RuntimeError('limits not set')
bad = Solver(False)
try: module.configure_solver(bad, 'limits')
except ValueError: pass
else: raise RuntimeError('rejected limits accepted')
if not bad.called: raise RuntimeError('rejected limits not attempted')
module.check_boolean_lp_point = lambda *args: 310
try: module.verify_witness(None, [])
except ValueError: pass
else: raise RuntimeError('below-threshold point accepted')
"""
    subprocess.run([sys.executable, "-O", "-c", code, str(FOLDER)], cwd=tmp_path, check=True, timeout=30)
    assert not list(tmp_path.iterdir())
