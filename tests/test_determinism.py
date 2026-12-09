"""Two builds of the same configuration must produce the same solver model and kernel.

Rust's HashMap/HashSet iteration order is randomised per process. If any loop that creates
solver variables, constraints or hints, or that allocates addresses, iterates such a map,
CP-SAT is handed a different model on every run and returns a different schedule, so no two
runs can be compared. Each build therefore runs in its own process.
"""

import hashlib
import os
import re
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from scripts import diff_cpsat_models  # noqa: E402


def _build(tmp_path, tag, extra):
    kernel = tmp_path / f"kernel_{tag}.json"
    sched = tmp_path / f"sched_{tag}.json"
    model = tmp_path / f"model_{tag}.pb"
    env = dict(os.environ, CPSAT_EXPORT_MODEL=str(model))
    cmd = [
        sys.executable,
        os.path.join(ROOT, "generate_ssa_kernel.py"),
        "-q",
        "--no-validate",
        "--output-json",
        str(sched),
        "--save-kernel",
        str(kernel),
        *extra,
    ]
    result = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=110)
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    return kernel, model


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.deep
@pytest.mark.parametrize(
    "extra",
    [
        ["--rounds", "2", "--batch-size", "16", "--cpsat-deterministic-time", "0.5"],
        # Gather round, CSE groups and symmetry ordering all contribute constraints here.
        ["--rounds", "5", "--batch-size", "16", "--cpsat-deterministic-time", "0.5"],
        ["--rounds", "3", "--batch-size", "16", "--cpsat-deterministic-time", "0.5", "--valu-shift", "alu"],
        # Wavefront greedy with split shifts, handed to CP-SAT as per-lane hints.
        [
            "--rounds",
            "3",
            "--batch-size",
            "64",
            "--cpsat-deterministic-time",
            "0.5",
            "--greedy-barriers",
            "none",
            "--greedy-priority",
            "wavefront",
            "--greedy-split-shift",
            "--cpsat-split-shift-hint",
        ],
    ],
    ids=["2r16", "5r16", "3r16-force-alu", "3r64-split-shift-hint"],
)
def test_cpsat_build_is_reproducible(tmp_path, extra):
    kernel_a, model_a = _build(tmp_path, "a", extra)
    kernel_b, model_b = _build(tmp_path, "b", extra)
    diffs = diff_cpsat_models.compare(diff_cpsat_models.load(str(model_a)), diff_cpsat_models.load(str(model_b)))
    assert not diffs, "solver model differs between two identical builds:\n" + "\n".join(diffs)
    assert _sha(kernel_a) == _sha(kernel_b), "same model and deterministic budget, different kernel"


@pytest.mark.deep
def test_vbroadcast_elimination_model_is_reproducible(tmp_path):
    """`capacity_valu` sums the vbroadcast-elimination literals. They were kept in a HashMap,
    so the row's terms came out in a different order in every process (8 literals at 2x16).
    Three processes, so a chance match of two hash orders cannot hide a regression."""
    extra = [
        "--rounds",
        "2",
        "--batch-size",
        "16",
        "--cpsat-deterministic-time",
        "0.2",
        "--enable-eliminate-vbroadcast",
    ]
    builds = [_build(tmp_path, tag, extra) for tag in "abc"]
    first = diff_cpsat_models.load(str(builds[0][1]))
    assert any(c.name.startswith("vb_elim_") for c in first.constraints), "control: no vbroadcast is eliminable"
    for kernel, model in builds[1:]:
        diffs = diff_cpsat_models.compare(first, diff_cpsat_models.load(str(model)))
        assert not diffs, "vb-elim model differs between two identical builds:\n" + "\n".join(diffs)
        assert _sha(kernel) == _sha(builds[0][0])


def test_greedy_build_is_reproducible(tmp_path):
    extra = ["--rounds", "5", "--batch-size", "32", "--use-greedy"]
    kernel_a, _ = _build(tmp_path, "a", extra)
    kernel_b, _ = _build(tmp_path, "b", extra)
    assert _sha(kernel_a) == _sha(kernel_b)


@pytest.mark.deep
@pytest.mark.parametrize(
    "extra",
    [
        [
            "--rounds",
            "3",
            "--batch-size",
            "64",
            "--use-greedy",
            "--greedy-barriers",
            "none",
            "--greedy-priority",
            "wavefront",
            "--greedy-split-shift",
        ],
        [
            "--rounds",
            "3",
            "--batch-size",
            "64",
            "--cpsat-deterministic-time",
            "0.5",
            "--greedy-barriers",
            "none",
            "--greedy-priority",
            "wavefront",
            "--greedy-split-shift",
            "--cpsat-split-shift-hint",
        ],
    ],
    ids=["greedy-split-shift", "cpsat-split-shift-hint"],
)
def test_scheduler_json_is_reproducible(tmp_path, extra):
    """The scheduler JSON is byte-identical across two runs of one build. Per-lane shifts
    exercise `valu_shift_debug.samples` (the first ten of each kind), and the CP-SAT build also
    writes `schedule_constraints` with its ordering rows; both once followed a hash order."""
    import json

    _build(tmp_path, "a", extra)
    _build(tmp_path, "b", extra)
    a, b = tmp_path / "sched_a.json", tmp_path / "sched_b.json"
    sched = json.loads(a.read_text())
    assert sched.get("valu_shift_debug", {}).get("samples"), "control: the build has per-lane shift samples"
    assert _sha(a) == _sha(b), "scheduler JSON differs between two runs of the same build"


@pytest.mark.deep
def test_diff_reports_reordered_constraints(tmp_path):
    """The diff tool must tell reordering apart from a real difference."""
    _, model_path = _build(tmp_path, "a", ["--rounds", "2", "--batch-size", "16", "--cpsat-deterministic-time", "0.2"])
    a = diff_cpsat_models.load(str(model_path))
    b = diff_cpsat_models.load(str(model_path))
    assert diff_cpsat_models.compare(a, b) == []
    first, second = b.constraints[0], b.constraints[1]
    tmp = type(first)()
    tmp.CopyFrom(first)
    first.CopyFrom(second)
    second.CopyFrom(tmp)
    diffs = diff_cpsat_models.compare(a, b)
    assert diffs and "different order" in diffs[0] and "index 0" in diffs[0]
    del b.constraints[5]
    assert "different entries" in "\n".join(diff_cpsat_models.compare(a, b))


@pytest.mark.deep
def test_deterministic_budget_reaches_the_solver_through_kwargs(tmp_path, monkeypatch, capfd):
    """The documented API is scheduler_rs.build_tick_tock_kernel_ssa(**args_to_build_kwargs(...)).

    The budget must travel in those kwargs (not through a side channel), be recorded in
    run_options, and stop the solve.

    A short deterministic budget and a single worker make the check independent of the
    runner's default worker count. Verify both the solver status and the time consumed.
    """
    import json

    import kernel_build_args
    import scheduler_rs

    monkeypatch.delenv("CPSAT_MAX_DETERMINISTIC_TIME", raising=False)
    sched = tmp_path / "sched.json"
    budget = 0.2
    kwargs = kernel_build_args.args_to_build_kwargs(
        None,
        output_json=str(sched),
        use_git_sha=False,
        rounds=2,
        batch_size=32,
        cpsat_workers=1,
        cpsat_time_limit=300.0,
        cpsat_deterministic_time=budget,
    )
    assert kwargs["cpsat_deterministic_time"] == budget
    kwargs["verbose"] = True
    scheduler_rs.build_tick_tock_kernel_ssa(**kwargs)
    with open(sched) as f:
        assert json.load(f)["run_options"]["cpsat_deterministic_time"] == budget
    captured = capfd.readouterr()
    log = captured.out + captured.err
    assert f"max_deterministic_time: {budget}" in log, "budget did not reach the solver parameters"
    status = re.search(r"SSA CP-SAT result: .*status (\w+)", log)
    assert status and status[1] == "Feasible", f"unexpected solver status: {status[1] if status else 'missing'}"
    consumed = re.search(r"^deterministic_time: ([0-9.eE+-]+)$", log, re.MULTILINE)
    assert consumed and float(consumed[1]) >= budget, "solve stopped before consuming the budget"
    assert "stopped on the wall-clock limit" not in log


@pytest.mark.deep
def test_environment_budget_is_recorded_when_no_option_is_given(monkeypatch):
    import json

    import kernel_build_args

    monkeypatch.setenv("CPSAT_MAX_DETERMINISTIC_TIME", "3.5")
    kwargs = kernel_build_args.args_to_build_kwargs(None, use_git_sha=False, rounds=2, batch_size=16)
    assert kwargs["cpsat_deterministic_time"] == 3.5
    assert json.loads(kwargs["run_options_json"])["cpsat_deterministic_time"] == 3.5
    assert os.environ["CPSAT_MAX_DETERMINISTIC_TIME"] == "3.5", "the inherited value must be left in place"


@pytest.mark.deep
@pytest.mark.parametrize("bad", ["0", "-1", "nan", "inf", "abc"])
def test_cli_rejects_invalid_deterministic_budget(bad):
    import argparse

    import kernel_build_args

    parser = argparse.ArgumentParser()
    kernel_build_args.add_kernel_build_args(parser)
    with pytest.raises(SystemExit):
        parser.parse_args(["--cpsat-deterministic-time", bad])


@pytest.mark.deep
@pytest.mark.parametrize("bad", [0.0, -1.0, float("nan"), float("inf")])
def test_binding_rejects_invalid_deterministic_budget(bad):
    import scheduler_rs

    with pytest.raises(ValueError, match="cpsat_deterministic_time"):
        scheduler_rs.build_tick_tock_kernel_ssa(
            forest_height=10,
            n_nodes=2047,
            batch_size=16,
            rounds=2,
            verbose=False,
            use_cpsat=True,
            cpsat_deterministic_time=bad,
        )
