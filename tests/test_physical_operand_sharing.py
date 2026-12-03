"""Keep pip OR-Tools isolated from the scheduler_rs pytest process."""

from pathlib import Path
import subprocess
import sys

import pytest


def test_physical_operand_sharing_cases():
    cases = Path(__file__).with_name("physical_operand_sharing_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-q", str(cases)], check=True)


@pytest.mark.parametrize("target", ["parent", "schedule", "bound", "casefold"])
def test_generator_refuses_aliases_before_native_or_bound_stage_writes(tmp_path, target):
    paths = {
        "schedule": tmp_path / "schedule.json",
        "parent": tmp_path / "schedule.json.operand-sharing-parent.kernel.json",
        "report": tmp_path / "schedule.json.operand-sharing.report.json",
        "bound": tmp_path / "schedule.bound.json",
        "kernel": tmp_path / "result.kernel.json",
    }
    if target == "casefold":
        probe = tmp_path / "case-probe"
        probe.touch()
        if not (tmp_path / "CASE-PROBE").exists():
            pytest.skip("case-sensitive filesystem")
        probe.unlink()
        paths["kernel"] = paths["parent"].with_name(paths["parent"].name.upper())
    else:
        for role, path in paths.items():
            if role != "kernel":
                path.write_text(role)
        paths["kernel"].hardlink_to(paths[target])
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    child = """
import sys
import generate_ssa_kernel as generator

def unexpected_build(*args, **kwargs):
    raise RuntimeError("a build ran before path validation")

generator.build_kernel_with_args = unexpected_build
generator.bound_stage = unexpected_build
sys.exit(generator.main())
"""
    argv = [
        sys.executable,
        "-c",
        child,
        "--execution-contract",
        "graded",
        "--physical-operand-sharing",
        "2",
        "--output-json",
        str(paths["schedule"]),
        "--save-kernel",
        str(paths["kernel"]),
    ]
    if target == "bound":
        argv.append("--cpsat-bound-stage")
    if target == "parent":
        argv.extend(("--scalar-issue-dtime", ".05"))
    result = subprocess.run(argv, capture_output=True, text=True, check=False)
    assert result.returncode == 2, result.stderr
    assert "aliases" in result.stderr
    assert before == {path.name: path.read_bytes() for path in tmp_path.iterdir()}


def test_generator_composes_both_physical_passes_and_chains_digests(tmp_path):
    import hashlib
    import json

    schedule = tmp_path / "schedule.json"
    final = tmp_path / "final.kernel.json"
    run = subprocess.run(
        [
            sys.executable,
            "generate_ssa_kernel.py",
            "-q",
            "--use-greedy",
            "--execution-contract",
            "graded",
            "--forest-height",
            "4",
            "--batch-size",
            "32",
            "--rounds",
            "4",
            "--physical-operand-sharing",
            ".05",
            "--scalar-issue-dtime",
            ".05",
            "--output-json",
            str(schedule),
            "--save-kernel",
            str(final),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    result = json.loads(final.read_text())
    provenance = result["physical_postpass"]
    assert json.loads(schedule.read_text())["physical_postpass"] == provenance
    sharing, selection = provenance["stages"]
    assert sharing["kind"] == "physical operand sharing" and selection["kind"] == "scalar issue selection"
    assert sharing["result_instruction_sha256"] == selection["parent_instruction_sha256"]
    assert (
        json.loads(Path(sharing["report"]).read_text())["result_instruction_sha256"]
        == (sharing["result_instruction_sha256"])
    )
    for path, expected in [
        (Path(provenance["parent_kernel"]), provenance["parent_instruction_sha256"]),
        (final, provenance["result_instruction_sha256"]),
    ]:
        instructions = json.loads(path.read_text())["instrs"]
        assert hashlib.sha256(json.dumps(instructions, separators=(",", ":")).encode()).hexdigest() == expected
    assert "PROVED - final stored words match" in run.stdout
    assert "PASSED - memory contract" in run.stdout
