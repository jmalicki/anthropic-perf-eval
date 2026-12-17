"""CP-SAT tagging and greedy-only resolution of alternative groups (`--greedy-alt-policy`,
scheduler_rs/src/kernel_builder/pipeline/passes/resolve_alt_groups.rs).

The stage-1 883 plan is a greedy build (about 7 s), so these pins run in the shallow tier. The
plan is built once as is, and once per policy (the plan with `greedy_alt_policy` in its build
options). Offered: 2 constant-recipe groups (`constant_materialization`, R42) and 124
Boolean-select FMA groups (`boolean_select_fma`, R24/R4).

- `first` keeps implementation 0: the kernel must be the recorded native 883 byte for byte.
- `floor` takes none (each FMA adds vector lanes and arithmetic lanes bind this emission's
  capacity floor; neither constant group lowers it): the same 883 kernel.
- `last` (ablation) takes all 126: the build is PROVED (kernel_dataflow, machine code equals the
  resolved SSA program) and PASSED (validation) at 899 cycles. It is the full-size check of the
  resolution path; the Rust differential tests check each source on its own fixture.
"""

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

import scheduler_rs
from kernel_build_args import add_kernel_build_args, args_to_build_kwargs, check_encoding_option_combinations

ROOT = Path(__file__).resolve().parents[1]
PLAN_883 = ROOT / "docs/studies/stage1-graded-883-plan.json"
KERNEL_883 = "4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b"
OFFERS = {"greedy-alt-constant-offers": 2, "greedy-alt-select-offers": 124, "greedy-alt-offers": 126}


def digest(path):
    instrs = json.loads(path.read_text())["instrs"]
    return hashlib.sha256(json.dumps(instrs, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


def test_tag_leaves_the_build_on_whole_kernel_cpsat():
    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    assert parser.parse_args([]).greedy_alt_policy == "off"
    args = parser.parse_args(["--greedy-alt-policy", "tag"])
    options = args_to_build_kwargs(args, use_git_sha=False)
    assert options["use_cpsat"]
    assert options["greedy_alt_policy"] == json.loads(options["run_options_json"])["greedy_alt_policy"] == "tag"
    for flag in ("--use-greedy", "--window-contract"):
        with pytest.raises(ValueError, match="requires whole-kernel CP-SAT"):
            args_to_build_kwargs(parser.parse_args(["--greedy-alt-policy", "tag", flag]), use_git_sha=False)


@pytest.mark.parametrize(
    "options",
    [
        {"use_cpsat": False},
        {"use_cpsat": True, "window_contract_json": "{}"},
        {"use_cpsat": True, "subprogram_json": "{}"},
        {"use_cpsat": True, "emit_only": True},
    ],
)
def test_binding_requires_whole_kernel_for_tag(options):
    with pytest.raises(ValueError, match="requires whole-kernel CP-SAT"):
        scheduler_rs.build_tick_tock_kernel_ssa(3, 15, 16, 1, verbose=False, greedy_alt_policy="tag", **options)


def test_policy_needs_the_greedy():
    options = {"greedy_alt_policy": "first"}
    with pytest.raises(ValueError, match="greedy-only"):
        check_encoding_option_combinations(lambda key, default=None: options.get(key, default))
    options["use_greedy"] = True
    check_encoding_option_combinations(lambda key, default=None: options.get(key, default))


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"greedy_alt_policy": "priced"}, "Invalid greedy_alt_policy 'priced'.*tag"),
        ({"greedy_alt_policy": "first", "use_cpsat": True}, "greedy-only"),
    ],
)
def test_binding_rejects_unknown_policies_and_cpsat(kwargs, message):
    with pytest.raises(ValueError, match=message):
        scheduler_rs.build_tick_tock_kernel_ssa(3, 15, 16, 1, verbose=False, **kwargs)


def build(plan, out):
    """The plan's own build (`greedy_neighbourhood --control-only`): its row and kernel digest."""
    report = out.with_suffix(".json")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.research.greedy_neighbourhood",
            "--plan",
            str(plan),
            "--only",
            "plan/justify10",
            "--control-only",
            "--out",
            str(out),
            "--json",
            str(report),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=1200,
    )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    row = json.loads(report.read_text())["arms"]["control"]["plan/justify10"]
    assert not row.get("invalid"), row
    assert row.get("proved") and row.get("passed"), row
    return row | {"digest": digest(out / "control.plan.justify10.kernel.json")}


@pytest.fixture(scope="module")
def plan_builds(tmp_path_factory):
    """The 883 plan as is (`off`), then once per policy: four greedy builds in all."""
    out = tmp_path_factory.mktemp("greedy-alt")
    plan = json.loads(PLAN_883.read_text())
    options = dict(plan["build_options"], execution_contract="graded", memory_contract="frame-preserving")
    rows = {}
    for policy in ("off", "first", "floor", "last"):
        variant = out / f"plan-{policy}.json"
        # Leave the policy unset in the control to exercise the actual default.
        arm = options if policy == "off" else dict(options, greedy_alt_policy=policy)
        variant.write_text(json.dumps(plan | {"build_options": arm}))
        rows[policy] = build(variant, out / policy)
        if policy != "last":
            assert rows[policy]["cycles"] == 883
    return rows


def sites(row):
    return {key: value for key, value in row["transform_sites"].items() if key.startswith("greedy-alt")}


def test_first_reproduces_the_native_883(plan_builds):
    assert plan_builds["off"]["digest"] == KERNEL_883
    assert sites(plan_builds["off"]) == {}
    assert plan_builds["first"]["digest"] == KERNEL_883
    assert sites(plan_builds["first"]) == OFFERS | {"greedy-alt-taken": 0}


def test_floor_takes_no_group_on_the_883_plan(plan_builds):
    assert sites(plan_builds["floor"]) == OFFERS | {"greedy-alt-taken": 0}
    assert plan_builds["floor"]["digest"] == KERNEL_883


def test_last_resolves_every_group_and_still_proves(plan_builds):
    row = plan_builds["last"]
    assert sites(row) == OFFERS | {"greedy-alt-taken": 126}
    assert row["proved"] and row["passed"]
    assert row["cycles"] == 899


def _cpsat_options(policy):
    from solver.emission_plan import expand_plan

    plan = json.loads(PLAN_883.read_text())
    forms = {f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])}
    return dict(
        plan["build_options"],
        emission_plan=expand_plan(plan, 16, 32, 10),
        rounds=16,
        batch_size=256,
        forest_height=10,
        execution_contract="graded",
        memory_contract="frame-preserving",
        address_forms=forms,
        use_greedy=False,
        greedy_alt_policy=policy,
        cpsat_split_shift_hint=True,
        cpsat_greedy_bounds="policy-only",
        cpsat_greedy_alap_slack="none",
        cpsat_symmetry_rows="none",
        cpsat_objective="makespan",
        cpsat_deterministic_time=4,
        cpsat_time_limit=900,
        cpsat_workers=1,
        cpsat_interleave=True,
        cpsat_random_seed=0,
    )


def _export_only(monkeypatch, path, **options):
    from kernel_build_args import build_kernel_with_args

    monkeypatch.setenv("CPSAT_EXPORT_MODEL", str(path))
    monkeypatch.setenv("CPSAT_EXPORT_ONLY", "1")
    monkeypatch.setenv("SCHEDULER_NO_EXPORT_ON_ERROR", "1")
    with pytest.raises(RuntimeError, match="CP-SAT export-only: model written without solving"):
        build_kernel_with_args(output_json=str(path.with_suffix(".json")), verbose=False, **options)


def _check_launch_bound(monkeypatch, path, options, expected):
    """The control keeps the entire original model, including the hint and pooled rows."""
    from scripts.diff_cpsat_models import load

    model = load(str(path))
    (index,) = [i for i, row in enumerate(model.constraints) if row.name == "makespan_ge_launch_service"]
    row = model.constraints.pop(index)
    assert not row.enforcement_literal
    assert list(row.linear.vars) == list(model.objective.vars)
    assert list(row.linear.coeffs) == [1]
    assert list(row.linear.domain) == [expected, (1 << 63) - 1]
    assert any(ct.name == "pooled_issue_terminal_full_flow" for ct in model.constraints)
    # Compare hashes so a failure does not pretty-print two 350k-row models.
    digest = hashlib.sha256(model.SerializeToString()).digest()
    del model
    control = path.with_name("control.pb")
    _export_only(monkeypatch, control, debug_ablation="disable-launch-bound", **options)
    assert digest == hashlib.sha256(load(str(control)).SerializeToString()).digest()


@pytest.mark.deep
@pytest.mark.timeout(1200)
def test_untagged_883_launch_bound(tmp_path, monkeypatch):
    options = _cpsat_options("off")
    path = tmp_path / "untagged.pb"
    _export_only(monkeypatch, path, **options)
    _check_launch_bound(monkeypatch, path, options, 882)


@pytest.mark.deep
@pytest.mark.timeout(1200)
def test_tag_preserves_the_883_hint_and_opens_composable_groups(tmp_path, capfd, monkeypatch):
    """Keep the original timing hint, including the lane dates, across all proposal families."""
    from kernel_build_args import build_kernel_with_args

    path = tmp_path / "tagged.pb"
    monkeypatch.setenv("CPSAT_EXPORT_MODEL", str(path))
    options = _cpsat_options("tag")
    instrs, stats = build_kernel_with_args(output_json=str(tmp_path / "schedule.json"), verbose=False, **options)
    out, err = capfd.readouterr()
    assert "The solution hint is complete and is feasible. Its objective value is 883" in out + err
    counts = dict(stats["transform_sites"])
    assert counts["tag-select-offers"] == 124
    assert counts["tag-constant-offers"] == 2
    assert counts["tag-unit-fma-offers"] == 32
    assert counts["tag-address-offers"] == 56
    assert counts["tag-offers"] == 214
    assert counts["tag-optional-broadcasts"] == 3
    assert 0 <= counts["tag-taken"] <= counts["tag-offers"]
    assert len(instrs) <= 883
    _check_launch_bound(monkeypatch, path, options, 880)
