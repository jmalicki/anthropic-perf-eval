"""Historical native objective reports can predate scope and gap provenance."""

import pytest

from scripts.analyze_ablation import print_arm_detail, print_summary_table


@pytest.mark.parametrize(
    "metadata, solver_label, verified_time",
    [
        ({}, "PROOF UNVERIFIED", False),
        ({"lb_scope_version": 1, "lb_cycles": 11}, "PROOF UNVERIFIED", False),
        ({"lb_scope_version": 1, "lb_scope": "local_window"}, "OPTIMAL (scope local_window)", False),
        ({"lb_scope_version": 1}, "OPTIMAL", True),
    ],
)
def test_saved_ablation_optimum_provenance(metadata, solver_label, verified_time, capsys):
    record = {
        "arm_name": "historical",
        "solver_status": "OPTIMAL",
        "time_to_optimum": 0.1,
        "makespan": 12,
        "json_data": {"lb_cycles": 12, "total_cycles": 12, "lb_scope": "emission", **metadata},
    }
    print_arm_detail(0, record, True)
    detail = capsys.readouterr().out
    assert f"Solver status: {solver_label}\n" in detail
    assert ("Time to optimum" in detail) == verified_time
    if "lb_scope_version" not in metadata:
        assert "Lower bound cycles" not in detail
        assert "Solver bound unverified" in detail
    print_summary_table([record])
    assert solver_label in capsys.readouterr().out


@pytest.mark.parametrize("external_cycles", [12, 13])
@pytest.mark.parametrize("embedded_cycles", [None, 12, 13])
def test_reanalyze_cli_prints_only_verified_bound_and_gap(tmp_path, external_cycles, embedded_cycles):
    import json
    from pathlib import Path
    import subprocess
    import sys

    archive = tmp_path / "ablation.json"
    arm = {
        "arm_name": "archive",
        "solver_status": "OPTIMAL",
        "extra_args": [],
        "makespan": 12,
        "lb_cycles": 12,
        "lb_scope": "emission",
        "optimality_gap": 0.0,
    }

    def schedule(cycles):
        return {"total_cycles": cycles, "lb_cycles": cycles, "lb_scope": "emission", "lb_scope_version": 1}

    external = tmp_path / "schedule.json"
    external.write_text(json.dumps(schedule(external_cycles)))
    arm["output_json"] = str(external)
    if embedded_cycles is not None:
        arm["json_data"] = schedule(embedded_cycles)
    archive.write_text(json.dumps({"results": [arm]}))
    script = Path(__file__).resolve().parents[1] / "scripts/run_ablation.py"
    output = subprocess.check_output([sys.executable, str(script), "--reanalyze", str(archive)], text=True)
    assert "Makespan: 12 cycles" in output
    assert json.loads(archive.read_text())["results"][0].get("json_data") == arm.get("json_data")
    if embedded_cycles == 12:
        assert (
            "Status: OPTIMAL" in output
            and "Gap: 0.0000" in output
            and "Lower bound: 12 cycles (scope emission)" in output
        )
    else:
        assert "Status: PROOF UNVERIFIED" in output and "OPTIMAL" not in output
        assert "Gap:" not in output and "Lower bound:" not in output


@pytest.mark.parametrize("identity", ["absent", "changed", "verified"])
def test_reanalysis_requires_original_log_bytes(tmp_path, identity, capsys):
    from hashlib import sha256
    import json

    from scripts.run_ablation import _do_reanalyze

    log = tmp_path / "arm.log"
    log.write_text("Validation: PASSED\n")
    arm = {"arm_name": "test", "extra_args": [], "log_file": str(log), "validation_passed": False}
    if identity != "absent":
        arm["log_sha256"] = sha256(log.read_bytes() if identity == "verified" else b"earlier run").hexdigest()
    archive = tmp_path / "results.json"
    archive.write_text(json.dumps({"results": [arm]}))
    assert _do_reanalyze(str(archive)) == 0
    passed = identity == "verified"
    assert f"Validation: {'PASSED' if passed else 'FAILED'}" in capsys.readouterr().out
    assert json.loads(archive.read_text())["results"][0]["validation_passed"] is passed


def test_arm_owns_each_capture_even_when_subprocess_fails(tmp_path, monkeypatch, capsys):
    import json
    from pathlib import Path

    from scripts.run_ablation import print_summary, run_arm

    monkeypatch.chdir(tmp_path)
    schedule = {"total_cycles": 13, "lb_cycles": 13, "lb_scope": "emission", "lb_scope_version": 1}
    stale = tmp_path / "scheduler_output_repeat.json"
    stale.write_text(json.dumps(schedule))
    (tmp_path / "generate_ssa_kernel.py").write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "dest = Path(sys.argv[sys.argv.index('--output-json') + 1])\n"
        "assert not dest.exists()\n"
        "if '--write' in sys.argv:\n"
        f"    dest.write_text({json.dumps(schedule)!r})\n"
        "print('status: OPTIMAL')\n"
        "sys.exit(int('--fail' in sys.argv))\n"
    )
    arms = [run_arm("repeat", args, 1, 1, 1, "", quiet=True) for args in ("--write", "--fail", "--write --fail")]
    assert [r["return_code"] for r in arms] == [0, 1, 1]
    assert [r["json_data"] for r in arms] == [schedule, None, schedule]
    assert [r["makespan"] for r in arms] == [13, None, 13]
    for field in ("output_json", "log_file"):
        assert len({r[field] for r in arms}) == 3
    assert not Path(arms[1]["output_json"]).exists()
    assert json.loads(stale.read_text()) == schedule
    capsys.readouterr()
    for i, arm in enumerate(arms):
        print_summary([arm])
        report = capsys.readouterr().out
        assert ("Lower bound: 13 cycles" in report) == (i == 0)
        assert ("Status: OPTIMAL" in report) == (i == 0)
        if i:
            assert "Gap:" not in report
            assert "Status: PROOF UNVERIFIED" in report
