"""Run the export adapter out of process, away from the native scheduler."""

import gzip
import json
from pathlib import Path
import subprocess
import sys

from ortools.sat import cp_model_pb2
import pytest


def _run(source, out, *options, success=True):
    result = subprocess.run(
        [sys.executable, "-m", "scripts.research.reduction_stage", source, "--out", out, *options],
        text=True,
        capture_output=True,
    )
    assert (result.returncode == 0) == success, result.stdout + result.stderr
    return result.stderr


def test_lifted_floor_omits_all_target_restrictions_and_preserves_witness(tmp_path):
    # Two mandatory jobs, two possible ticks, one unit slot per tick.
    p = cp_model_pb2.CpModelProto()
    p.variables.add(name="makespan", domain=[1, 2])
    p.objective.vars.append(0)
    p.objective.coeffs.append(1)
    p.objective.scaling_factor = 1
    for i in (1, 2):
        p.variables.add(name=f"c{i}", domain=[0, 1])
        iv = p.constraints.add().interval
        iv.size.offset = 1
        iv.start.vars.append(i)
        iv.start.coeffs.append(1)
        iv.end.CopyFrom(iv.start)
        iv.end.offset = 1
    cap = p.constraints.add().cumulative
    cap.capacity.offset = 1
    for i in (1, 2):
        cap.intervals.append(i - 1)
        cap.demands.add(offset=1)
        p.constraints.add().linear.CopyFrom(
            cp_model_pb2.LinearConstraintProto(vars=[0, i], coeffs=[1, -1], domain=[1, 2])
        )
    p.solution_hint.vars.extend([0, 1, 2])
    p.solution_hint.values.extend([2, 1, 0])
    source = tmp_path / "model.pb"
    source.write_bytes(p.SerializeToString())
    out = tmp_path / "proof"
    _run(source, out, "--target", "1")
    _run(source, out, "--target", "1", "--check")
    assert json.loads((out / "receipt.json").read_bytes())["certified_floor"] == 2
    lifted = cp_model_pb2.CpModelProto.FromString((out / "lifted.pb").read_bytes())
    floor = lifted.constraints.pop().linear
    assert list(floor.vars) == [0] and list(floor.coeffs) == [1] and floor.domain[0] == 2
    assert lifted == p
    for arm in ("base", "dates", "windows", "joint"):
        m = cp_model_pb2.CpModelProto.FromString((out / f"{arm}.pb").read_bytes())
        assert not m.solution_hint.vars and m.constraints[len(p.constraints)].linear.domain[-1] == 1
    _run(source, out, "--target", "2", "--check", success=False)
    (out / "lifted.pb").write_bytes(source.read_bytes())
    assert "replay mismatch" in _run(source, out, "--target", "1", "--check", success=False)
    _run(source, tmp_path / "open")
    assert not (tmp_path / "open/lifted.pb").exists()
    p.solution_hint.values[1] = 0
    source.write_bytes(p.SerializeToString())
    assert "violates cumulative" in _run(source, tmp_path / "bad", success=False)


@pytest.mark.deep
def test_reduced_native_export_proved_floor(tmp_path):
    source = tmp_path / "model.pb"
    source.write_bytes(gzip.decompress(Path("docs/research/cpsat-lab-reduced/native-model.pb.gz").read_bytes()))
    out = tmp_path / "proof"
    _run(source, out, "--target", "78")
    assert json.loads((out / "receipt.json").read_bytes())["certified_floor"] == 79
    _run(source, tmp_path / "at_optimum", "--target", "79")
    assert not (tmp_path / "at_optimum/lifted.pb").exists()
