"""Exercise the full warm-tail CLI without loading pip OR-Tools next to scheduler_rs."""

import json
import subprocess
import sys


def test_warm_tail_reaches_planted_optimum_without_moving_the_prefix(tmp_path):
    model = tmp_path / "source.pb"
    subprocess.run(
        [
            sys.executable,
            "-c",
            "from scripts.research.cpsat_incumbent_cases import make_case; "
            "import sys; m,_=make_case(12,(9,),(2,1)); assert m.export_to_file(sys.argv[1])",
            str(model),
        ],
        check=True,
    )
    source = model.read_bytes()
    out = tmp_path / "run"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.research.cpsat_incumbent_neighborhood",
            str(model),
            "--out",
            str(out),
            "--strategy",
            "warm-tail",
            "--span",
            "6",
            "--slice-time",
            "0.25",
            "--deterministic-time",
            "1",
            "--target",
            "12",
            "--full-fraction",
            "0",
        ],
        check=True,
    )
    from ortools.sat import cp_model_pb2

    assert model.read_bytes() == source
    proto = cp_model_pb2.CpModelProto.FromString(source)
    seed = dict(zip(proto.solution_hint.vars, proto.solution_hint.values, strict=True))
    report = json.loads((out / "report.json").read_text())
    assert report["initial_incumbent"] == 13 and report["incumbent"] == 12
    [attempt] = report["attempts"]
    assert (attempt["target"], attempt["span"], attempt["seam"]) == (13, 6, 10)
    result = json.loads((out / "solution.json").read_text())
    for i, var in enumerate(proto.variables):
        if var.name.startswith("c") and seed[i] < 7:
            assert result[i] == seed[i]
