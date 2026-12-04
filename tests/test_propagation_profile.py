"""Regression checks for projected-domain comparisons. Keep OR-Tools out of pytest collection."""

import gzip
import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts.research.propagation_profile import compare


def test_holes_and_incomparable_domains():
    result = compare({"x": [0, 1, 4, 6], "y": [1, 2]}, {"y": [2, 2], "x": [0, 0, 3, 5]})
    assert result["relations"] == {"mixed": 1, "tighter": 1}
    assert (result["removed_values"], result["added_values"]) == (3, 1)
    assert (result["baseline_values"], result["candidate_values"]) == (7, 5)
    with pytest.raises(ValueError, match="same nonempty"):
        compare({"x": [0, 2]}, {"y": [0, 2]})


@pytest.mark.parametrize("stage", ["presolve", "root"])
def test_feasibility_probe_keeps_nonoptimal_value(tmp_path, stage):
    model = tmp_path / "model.pb"
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
from pathlib import Path
import sys
from ortools.sat import cp_model_pb2 as pb

m = pb.CpModelProto()
m.variables.add(name="x", domain=[0, 4])
m.variables.add(name="y", domain=[0, 4])
m.constraints.add().linear.CopyFrom(pb.LinearConstraintProto(vars=[0, 1], coeffs=[1, -1], domain=[0, 0]))
m.objective.vars.append(0)
m.objective.coeffs.append(1)
Path(sys.argv[1]).write_bytes(m.SerializeToString())
""",
            str(model),
        ],
        check=True,
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.research.propagation_profile",
            str(model),
            str(model),
            "--project",
            "x",
            "--fix",
            "y=3",
            "--upper",
            "x=3",
            "--stage",
            stage,
            "--details",
            str(tmp_path / "variables.json.gz"),
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        capture_output=True,
        text=True,
    )
    report = json.loads(result.stdout)
    assert report["between_arms"]["x"]["relations"] == {"equal": 1}
    assert report["baseline"]["within_arm"]["x"]["examples"][0]["candidate"] == [3, 3]
    with gzip.open(tmp_path / "variables.json.gz", "rt") as stream:
        assert json.load(stream)["domains"]["candidate"]["reported_domains"]["x"]["x"] == [3, 3]


def test_infeasible_arm_still_checks_projected_names(tmp_path):
    baseline, candidate = tmp_path / "a.pb", tmp_path / "b.pb"
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
from pathlib import Path
import sys
from ortools.sat import cp_model_pb2 as pb

for name, path in zip(("x", "y"), sys.argv[1:]):
    model = pb.CpModelProto()
    model.variables.add(name=name, domain=[0, 1])
    if name == "y":
        model.constraints.add().linear.CopyFrom(pb.LinearConstraintProto(vars=[0], coeffs=[1], domain=[2, 2]))
    Path(path).write_bytes(model.SerializeToString())
""",
            str(baseline),
            str(candidate),
        ],
        check=True,
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.research.propagation_profile",
            str(baseline),
            str(candidate),
            "--project",
            "x|y",
        ],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "different projected variable names" in result.stderr
    assert not result.stdout


def test_standalone_package_cases():
    package = Path(__file__).resolve().parents[1] / "packages" / "cpsat_lab"
    subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", "profile_cases.py"],
        cwd=package,
        check=True,
    )
