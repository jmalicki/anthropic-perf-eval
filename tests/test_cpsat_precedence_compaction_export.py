"""Exercise optional precedence compaction through native model export and solve."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.deep

ROOT = Path(__file__).resolve().parents[1]


def _run(tmp_path, compact):
    path = tmp_path / ("compact.pb" if compact else "baseline.pb")
    schedule = tmp_path / ("compact.json" if compact else "baseline.json")
    env = dict(os.environ, CPSAT_EXPORT_MODEL=str(path))
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "generate_ssa_kernel.py"),
            "--rounds",
            "2",
            "--batch-size",
            "16",
            "--cpsat-deterministic-time",
            "0.3",
            "--cpsat-time-limit",
            "100",
            "--validate",
            "--save-kernel",
            str(schedule.with_suffix(".kernel.json")),
            "-q",
            "--output-json",
            str(schedule),
            *(["--no-cpsat-compact-precedence"] if not compact else []),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=150,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-4000:]
    assert json.loads(schedule.read_text())["run_options"]["cpsat_tuning"]["compact_precedence"] is compact
    from ortools.sat import cp_model_pb2

    model = cp_model_pb2.CpModelProto()
    model.ParseFromString(path.read_bytes())
    return model


def _without_interval_refs(constraint):
    copy = type(constraint)()
    copy.CopyFrom(constraint)
    kind = copy.WhichOneof("constraint")
    if kind == "cumulative":
        del copy.cumulative.intervals[:]
    elif kind == "no_overlap":
        del copy.no_overlap.intervals[:]
    elif kind == "no_overlap_2d":
        del copy.no_overlap_2d.x_intervals[:]
        del copy.no_overlap_2d.y_intervals[:]
    return copy.SerializeToString()


def _interval_refs(constraint):
    kind = constraint.WhichOneof("constraint")
    if kind == "cumulative":
        return [list(constraint.cumulative.intervals)]
    if kind == "no_overlap":
        return [list(constraint.no_overlap.intervals)]
    if kind == "no_overlap_2d":
        return [list(constraint.no_overlap_2d.x_intervals), list(constraint.no_overlap_2d.y_intervals)]
    return []


def test_compacted_native_export_preserves_model_and_interval_references(tmp_path):
    baseline = _run(tmp_path, False)
    compact = _run(tmp_path, True)
    # This checks every top-level field, including variables, objective, hint, assumptions,
    # and search strategy, while allowing only constraint deletion and index remapping.
    base_metadata, compact_metadata = type(baseline)(), type(compact)()
    base_metadata.CopyFrom(baseline)
    compact_metadata.CopyFrom(compact)
    base_metadata.ClearField("constraints")
    compact_metadata.ClearField("constraints")
    assert base_metadata == compact_metadata

    old_to_new = {}
    removed = []
    new_index = 0
    for old_index, old in enumerate(baseline.constraints):
        if new_index < len(compact.constraints) and _without_interval_refs(old) == _without_interval_refs(
            compact.constraints[new_index]
        ):
            old_to_new[old_index] = new_index
            new_index += 1
        else:
            removed.append(old)
    assert new_index == len(compact.constraints)
    assert removed, "the native treatment should physically remove rows in this fixture"
    assert all(c.WhichOneof("constraint") == "linear" for c in removed)
    assert len(compact.constraints) == len(baseline.constraints) - len(removed)
    for old_index, new_index in old_to_new.items():
        old, new = baseline.constraints[old_index], compact.constraints[new_index]
        assert [[old_to_new[i] for i in refs] for refs in _interval_refs(old)] == _interval_refs(new)


def test_window_exports_ignore_compaction_setting(tmp_path):
    """Window probes keep their raw models even when whole-kernel compaction is on."""
    exports = []
    for enabled in (False, True):
        name = "enabled" if enabled else "disabled"
        directory = tmp_path / name
        directory.mkdir()
        spec = {
            "window_sizes": [5],
            "stride_fraction": 1.0,
            "encodings": ["free"],
            "sweep": True,
            "rolling": False,
            "cycle_range": [0, 1],
            "deterministic_time": 0.1,
            "time_limit_secs": 60,
            "workers": 1,
            "output": str(tmp_path / f"{name}-report.json"),
        }
        spec_path = tmp_path / f"{name}-spec.json"
        spec_path.write_text(json.dumps(spec))
        env = dict(os.environ, CPSAT_EXPORT_MODEL_DIR=str(directory), CPSAT_WINDOW_PROBE=str(spec_path))
        env.pop("CPSAT_EXPORT_MODEL", None)
        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / "generate_ssa_kernel.py"),
                "--rounds",
                "2",
                "--batch-size",
                "16",
                "--no-validate",
                "--output-json",
                str(tmp_path / f"{name}-schedule.json"),
                "--cpsat-deterministic-time",
                "0.1",
                "--cpsat-time-limit",
                "60",
                "-q",
                "--cpsat-compact-precedence" if enabled else "--no-cpsat-compact-precedence",
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=100,
        )
        assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-4000:]
        files = sorted(directory.glob("*.pb"))
        assert files, "the window probe did not export any models"
        exports.append([path.read_bytes() for path in files])
    assert exports[0] == exports[1]
