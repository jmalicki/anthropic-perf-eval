"""`--window-contract`: windowed CP-SAT contraction of the warm start (cpsat_scheduler/window.rs).

Shallow:
- argument checks (CP-SAT only; the warm-start gate needs the contract);
- a 2-round smoke build with two head windows and a tail window (deterministic time 2, one worker),
  PROVED and PASSED;
- the warm-start gate (no CP-SAT solve): with `--cpsat-greedy-bounds policy-only` and
  `--cpsat-split-shift-hint` the CP-SAT path's warm start equals the greedy-only schedule, op for op
  (docs/research/window-contract-883.md: without the hint the CP-SAT path drops split shifts).

Deep: compare both policy-only warm starts on the stage-1 883 plan, with the no-hint result
diagnostic only. With the split-shift hint, the schedule matches greedy op for op, and the all-fixed
check (zero windows) emits the recorded native 883 kernel. Window bounds are not pinned.
"""

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

import scheduler_rs
from kernel_build_args import add_kernel_build_args, window_contract_spec

ROOT = Path(__file__).resolve().parents[1]
PLAN_883 = ROOT / "docs/studies/stage1-graded-883-plan.json"
KERNEL_883 = "4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b"
SHAPED = [
    "--greedy-barriers", "none", "--greedy-priority", "wavefront", "--greedy-split-shift",
    "--pressure-inflation-threshold", "0.95", "--greedy-justify", "10",
]  # fmt: skip
# As SHAPED, without split shifts or justification: a looser warm start (2 rounds: 40 cycles).
LOOSE = ["--greedy-barriers", "none", "--greedy-priority", "wavefront", "--pressure-inflation-threshold", "0.95"]


def options(**values):
    return lambda key, default=None: values.get(key, default)


def test_spec_needs_cpsat_and_the_gate_needs_the_contract():
    assert window_contract_spec(options()) is None
    with pytest.raises(ValueError, match="cannot run with --use-greedy"):
        window_contract_spec(options(window_contract=True, use_greedy=True))
    with pytest.raises(ValueError, match="needs --window-contract"):
        window_contract_spec(options(window_contract_warm_start="warm.json"))
    spec = window_contract_spec(
        options(
            window_contract=True, window_contract_head=(60, 3), window_contract_tail=120, window_contract_dtime=30.0
        )
    )
    assert spec["contract"] == {"head_window": 60, "head_count": 3, "tail_window": 120}
    assert (spec["sweep"], spec["rolling"], spec["deterministic_time"]) == (False, False, 30.0)


def test_window_contract_options_need_the_contract():
    for name, value in (
        ("window_contract_head", (30, 2)),
        ("window_contract_tail", 0),
        ("window_contract_dtime", 5.0),
        ("window_contract_workers", 1),
        ("window_contract_report", "other.json"),
    ):
        with pytest.raises(ValueError, match="needs --window-contract"):
            window_contract_spec(options(**{name: value}))


def test_explicit_cli_defaults_still_need_the_contract():
    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    assert window_contract_spec(vars(parser.parse_args([])).get) is None
    defaults = window_contract_spec(vars(parser.parse_args(["--window-contract"])).get)
    for option, value in (
        ("head", "60:3"),
        ("tail", "120"),
        ("dtime", "30"),
        ("workers", "2"),
        ("report", "window_contract.json"),
    ):
        args = parser.parse_args([f"--window-contract-{option}", value])
        with pytest.raises(ValueError, match=f"--window-contract-{option} needs --window-contract"):
            window_contract_spec(vars(args).get)
        args.window_contract = True
        assert window_contract_spec(vars(args).get) == defaults


@pytest.mark.parametrize(("mode", "value"), [("emit_only", True), ("subprogram_json", "{}")])
def test_binding_refuses_a_window_spec_when_scheduling_is_bypassed_or_cut(mode, value):
    with pytest.raises(ValueError, match=rf"window_contract_json.*{mode}"):
        scheduler_rs.build_tick_tock_kernel_ssa(
            3, 15, 16, 1, verbose=False, use_cpsat=True, window_contract_json="{}", **{mode: value}
        )


def test_binding_refuses_a_window_spec_without_cpsat():
    with pytest.raises(ValueError, match="needs use_cpsat=True"):
        scheduler_rs.build_tick_tock_kernel_ssa(3, 15, 16, 1, verbose=False, window_contract_json="{}")


def generate(*args, check=True, shape=SHAPED):
    contracts = ["--execution-contract", "graded", "--memory-contract", "frame-preserving"]
    command = [sys.executable, "generate_ssa_kernel.py", "--rounds", "2", "--batch-size", "16"]
    result = subprocess.run(
        [*command, *contracts, *shape, *map(str, args)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=900,
    )
    if check:
        assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    return result


@pytest.mark.parametrize(
    ("flags", "message"),
    [
        (["--window-contract"], "cannot run with --validate-only"),
        (["--window-contract-tail", "120"], "needs --window-contract"),
    ],
)
def test_validate_only_rejects_window_options(tmp_path, flags, message):
    result = generate("--validate-only", tmp_path / "missing.json", *flags, check=False)
    assert result.returncode == 2 and message in result.stderr


@pytest.mark.parametrize("option", ["--window-contract-report", "--window-contract-warm-start"])
def test_contract_outputs_cannot_overwrite_the_plan(tmp_path, option):
    plan = tmp_path / "plan.json"
    plan.write_text("original plan")
    alias = tmp_path / "alias.json"
    alias.hardlink_to(plan)
    result = generate(
        "--window-contract", option, alias, "--emission-plan", plan,
        "--output-json", tmp_path / "sched.json", "--save-kernel", tmp_path / "kernel.json", check=False,
    )  # fmt: skip
    assert result.returncode == 2 and "aliases" in result.stderr
    assert plan.read_text() == "original plan"


@pytest.mark.parametrize("stage", ["count_bounds_stage1", "bound_stage"])
def test_only_the_final_build_receives_the_window_contract(stage, monkeypatch, tmp_path):
    import generate_ssa_kernel as generator

    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    args = parser.parse_args([
        "--execution-contract", "graded", "--memory-contract", "frame-preserving",
        "--window-contract", "--window-contract-head", "40:2", "--window-contract-tail", "120",
        "--window-contract-dtime", "5", "--window-contract-workers", "1",
        "--window-contract-report", "report.json", "--window-contract-warm-start", "warm.json",
        "--output-json", str(tmp_path / "sched.json"),
    ])  # fmt: skip
    original = vars(args).copy()

    def stop_before_scheduling(**kwargs):
        assert not kwargs["use_cpsat"]
        assert kwargs["window_contract_json"] is None
        assert kwargs["execution_contract"] == "graded"
        raise RuntimeError("inspected greedy build")

    monkeypatch.setattr(scheduler_rs, "build_tick_tock_kernel_ssa", stop_before_scheduling)
    with pytest.raises(RuntimeError, match="inspected greedy build"):
        getattr(generator, stage)(args)
    assert vars(args) == original
    final = generator.args_to_build_kwargs(args, use_git_sha=False)
    assert final["use_cpsat"]
    assert json.loads(final["window_contract_json"]) == window_contract_spec(original.get)


def test_two_round_contract_proves_and_passes(tmp_path):
    report = tmp_path / "report.json"
    result = generate(
        "--cpsat-greedy-bounds", "policy-only", "--cpsat-split-shift-hint",
        "--window-contract", "--window-contract-head", "10:2", "--window-contract-tail", "10",
        "--window-contract-dtime", "2", "--window-contract-workers", "1", "--window-contract-report", report,
        "--validate", "--save-kernel", tmp_path / "kernel.json", "--output-json", tmp_path / "sched.json",
    )  # fmt: skip
    assert "PROVED" in result.stdout + result.stderr
    assert "PASSED" in result.stdout + result.stderr
    data = json.loads(report.read_text())
    assert data["base_check_status"].startswith("optimal")
    assert [(e["phase"], e["w"]) for e in data["entries"]] == [
        ("contract-head", 10),
        ("contract-head", 10),
        ("contract-tail", 10),
    ]
    assert all(e["saved"] >= 0 for e in data["entries"])


def test_an_improving_contract_is_rechecked_lowered_and_proved(tmp_path):
    """End to end through improvement: the default (full-bounds) warm start leaves room at 2 rounds,
    the windows shorten it, the full-model re-check confirms it, and the lowered kernel is PROVED
    and PASSED. Every window here closes (proved), in under a second."""
    report = tmp_path / "report.json"
    result = generate(
        "--window-contract", "--window-contract-head", "30:2", "--window-contract-tail", "30",
        "--window-contract-dtime", "5", "--window-contract-workers", "1", "--window-contract-report", report,
        "--validate", "--save-kernel", tmp_path / "kernel.json", "--output-json", tmp_path / "sched.json",
        shape=LOOSE,
    )  # fmt: skip
    output = result.stdout + result.stderr
    assert "PROVED" in output and "PASSED" in output
    data = json.loads(report.read_text())
    [(_, final)] = data["rolling_final"]
    assert final < data["base_makespan"], "no window improved: pick a looser warm start"
    assert sum(e["saved"] for e in data["entries"]) == data["base_makespan"] - final
    [(_, status)] = data["rolling_checks"]
    assert status.startswith(("optimal", "feasible")) and f"makespan {final}" in status
    assert len(json.loads((tmp_path / "kernel.json").read_text())["instrs"]) >= final


def test_warm_start_with_the_split_shift_hint_is_the_greedy_schedule(tmp_path):
    generate("--use-greedy", "--output-json", tmp_path / "greedy.json", "--save-kernel", tmp_path / "kernel.json")
    greedy = {op["id"]: op["cycle"] for op in json.loads((tmp_path / "greedy.json").read_text())["ssa_ops"]}
    warm_path = tmp_path / "warm.json"
    stopped = generate(
        "--cpsat-greedy-bounds", "policy-only", "--cpsat-split-shift-hint",
        "--window-contract", "--window-contract-warm-start", warm_path, "--output-json", tmp_path / "cpsat.json",
        "--window-contract-report", tmp_path / "report.json", check=False,
    )  # fmt: skip
    assert stopped.returncode != 0
    assert "stopped before any CP-SAT solve" in stopped.stdout + stopped.stderr
    assert not (tmp_path / "report.json").exists()
    warm = json.loads(warm_path.read_text())
    assert dict(map(tuple, warm["cycles"])) == greedy
    assert warm["makespan"] == max(greedy.values()) + 1


@pytest.mark.deep
@pytest.mark.timeout(1800)
def test_883_plan_contract_with_the_hint_emits_the_native_kernel(tmp_path):
    """Address forms come from a greedy baseline (as greedy_neighbourhood resolves them for the
    control); the CP-SAT path then runs only the all-fixed check and lowers the warm start."""
    script = tmp_path / "build.py"
    script.write_text(
        f"""
import json, sys
from pathlib import Path
sys.path.insert(0, {str(ROOT)!r})
from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.research.greedy_neighbourhood import resolve_address_encoding
from solver.emission_plan import expand_plan
out = Path({str(tmp_path)!r})
plan = json.loads(Path({str(PLAN_883)!r}).read_text())
options = dict(plan["build_options"], greedy_justify=10, rounds=16, batch_size=256, forest_height=10,
               execution_contract="graded", memory_contract="frame-preserving")
emission = expand_plan(plan, 16, 32, 10)
forms, _ = resolve_address_encoding(emission, options, out / "baseline.ssa.json", "aa" + "b" * 30)
variant = dict(options, use_greedy=False, cpsat_greedy_bounds="policy-only", cpsat_split_shift_hint=True,
               window_contract=True, window_contract_head=(60, 0), window_contract_tail=0,
               window_contract_report=str(out / "report.json"))
def build(config, name):
    return build_kernel_with_args(emission_plan=emission, output_json=str(out / name), verbose=False, **config, **forms)

build(options, "greedy.json")
for hint, name in [(False, "no-hint.json"), (True, "hinted.json")]:
    dump = dict(variant, cpsat_split_shift_hint=hint, window_contract_warm_start=str(out / name))
    try:
        build(dump, "unused.json")
    except RuntimeError as exc:
        if "stopped before any CP-SAT solve" not in str(exc):
            raise
    else:
        raise AssertionError("warm-start output must stop the build")
    assert not (out / "report.json").exists()

instrs, _ = build(variant, "sched.json")
save_kernel_to_json(instrs, str(out / "kernel.json"), 10, 256, 16, 123)
"""
    )
    # Isolated mode ignores PYTHONPATH, including any checkout inherited from the caller.
    result = subprocess.run([sys.executable, "-I", str(script)], cwd=ROOT, capture_output=True, text=True, timeout=1800)
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    greedy = {op["id"]: op["cycle"] for op in json.loads((tmp_path / "greedy.json").read_text())["ssa_ops"]}
    hinted = json.loads((tmp_path / "hinted.json").read_text())
    no_hint = json.loads((tmp_path / "no-hint.json").read_text())
    print(f"Policy-only warm start: {no_hint['makespan']} without split hint, {hinted['makespan']} with hint")
    assert dict(map(tuple, hinted["cycles"])) == greedy
    assert hinted["makespan"] == max(greedy.values()) + 1 == 883
    instrs = json.loads((tmp_path / "kernel.json").read_text())["instrs"]
    digest = hashlib.sha256(json.dumps(instrs, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()
    assert digest == KERNEL_883
    assert json.loads((tmp_path / "report.json").read_text())["base_check_status"].startswith("optimal (makespan 883")
