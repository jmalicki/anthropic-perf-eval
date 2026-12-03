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
    result = subprocess.run(argv, capture_output=True, text=True, check=False)
    assert result.returncode == 2, result.stderr
    assert "aliases" in result.stderr
    assert before == {path.name: path.read_bytes() for path in tmp_path.iterdir()}
