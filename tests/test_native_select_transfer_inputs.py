"""Reject fractional calendars and invalid budgets before starting a decision."""

from pathlib import Path
import subprocess
import sys


def test_select_transfer_inputs():
    study = Path(__file__).resolve().parents[1] / "docs/research/native-select-time-transfer/study.py"
    for budget in ("0", "-1", "inf", "nan"):
        result = subprocess.run(
            [sys.executable, str(study), "--source", "missing.pb", "--budget", budget], capture_output=True, text=True
        )
        assert result.returncode == 2 and "positive finite deterministic budget" in result.stderr
    program = """
import importlib.util, sys
spec = importlib.util.spec_from_file_location("select_study", sys.argv[1])
study = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = study
spec.loader.exec_module(study)
import gzip,json
source = study.load_source(study.NATIVE / "native-model.pb.gz")
native = json.loads(gzip.decompress((study.NATIVE / "native-54.solution.json.gz").read_bytes()))
study.verify_assignment(source, native)
idx = next(i for i,v in enumerate(source.variables) if v.name == "completion_c57")
native[idx] = source.variables[idx].domain[-1] + 1
try:
    study.verify_assignment(source, native)
except ValueError as exc:
    assert "variable domain" in str(exc)
else:
    raise AssertionError("invalid native assignment replayed")
model = study.cp_model.CpModel()
a = model.new_int_var(0, 2, "early")
b = model.new_int_var(0, 2, "late")
model.add(a + b == 2)
study.check_assignment(model, [1, 1])
for assignment in ([1.5, 0.5], [True, 1]):
    try:
        study.check_assignment(model, assignment)
    except ValueError as exc:
        assert "integer" in str(exc)
    else:
        raise AssertionError("noninteger calendar passed replay")
"""
    subprocess.run([sys.executable, "-c", program, str(study)], check=True)
