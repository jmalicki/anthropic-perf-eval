"""The public generator help and compatibility with archived ablation commands."""

import argparse
import json
import sys

import pytest

from generate_ssa_kernel import main
from kernel_build_args import add_kernel_build_args, args_to_build_kwargs


def test_help_views_exit_without_building(monkeypatch, capsys):
    def show(*argv):
        monkeypatch.setattr(sys, "argv", ["generate_ssa_kernel.py", *argv])
        with pytest.raises(SystemExit) as exc:
            main()
        assert exc.value.code == 0
        return " ".join(capsys.readouterr().out.split())

    common = show("--help")
    assert common == show("-h")
    assert "--rounds" in common and "--cpsat-deterministic-time" in common
    assert "--help all" in common and "--debug-ablation help" in common
    assert "--no-pause" not in common and "--cpsat-lane-model" not in common

    full = show("--help", "all")
    assert "--cpsat-lane-model" in full and "--no-pause" in full
    for output in (common, full):
        assert "--debug-ablation NAME" in output
        assert "--hint-passes" not in output and "--cpsat-makespan-interval" not in output
        assert "disable-makespan-floor" not in output

    experiments = show("--debug-ablation", "help")
    assert "disable-makespan-floor" in experiments and "hint-passes" in experiments
    assert "no-scratch-constraint" in experiments and "invalid on the real machine" in experiments


@pytest.fixture
def parser():
    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    return parser


@pytest.mark.parametrize(
    "name",
    [
        "no-cpsat-horizon-max-latency",
        "no-cpsat-horizon-num-ops",
        "no-cpsat-compact-precedence",
        "cpsat-makespan-interval",
        "cpsat-push-tasks-toward-start",
        "cpsat-select-precedence-pairs",
        "cpsat-fork-join-lags",
        "cpsat-guarded-flow-service",
        "cpsat-flow-pair-bound",
        "cpsat-scratch-cycle",
        "enable-scratch-tightening",
        "symmetry-precedence-integrated",
        "precedence-neutral-horizon",
        "no-cse-groups",
        "greedy-full-bounds",
        "hint-passes",
        "const-choice-hint-pass",
        "select-choice-hint-pass",
        "valu-shift-hint-pass",
        "schedule-with-fixed-choices",
        "enable-eliminate-vbroadcast",
        "bulk-move",
        "no-verify-scratch-conflict",
        "no-scratch-constraint",
    ],
)
def test_debug_ablation_matches_archived_invocation(parser, name):
    legacy = ["--cpsat-scratch-time", "cycle"] if name == "cpsat-scratch-cycle" else ["--" + name]
    args = parser.parse_args(["--debug-ablation", name])
    assert args == parser.parse_args(legacy)
    assert args != parser.parse_args([])
    assert args.debug_ablation is None
    assert legacy[0] not in parser.format_help()


def test_independent_ablations_compose_with_one_native_bound_selection(parser):
    args = parser.parse_args(
        [
            "--debug-ablation",
            "disable-pooled-issue",
            "--debug-ablation",
            "hint-passes",
            "--debug-ablation",
            "disable-makespan-bounds",
            "--debug-ablation",
            "no-cpsat-compact-precedence",
            "--debug-ablation",
            "cpsat-scratch-cycle",
        ]
    )
    kwargs = args_to_build_kwargs(args, use_git_sha=False)
    assert json.loads(kwargs["cpsat_tuning_json"]) == {
        "debug_ablation": "disable-makespan-bounds",
        "compact_precedence": False,
    }
    recorded = json.loads(kwargs["run_options_json"])
    for field in ("enable_const_choice_hint_pass", "enable_select_choice_hint_pass", "enable_valu_shift_hint_pass"):
        assert kwargs[field] is recorded[field] is True
    assert kwargs["cpsat_scratch_time"] == recorded["cpsat_scratch_time"] == "cycle"


def test_debug_ablation_uses_normal_validation_and_override_order(parser):
    args = parser.parse_args(["--debug-ablation", "hint-passes", "--select-choice", "fma"])
    with pytest.raises(ValueError, match="would overwrite"):
        args_to_build_kwargs(args, use_git_sha=False)
    enable = ["--cpsat-horizon-num-ops"]
    disable = ["--debug-ablation", "no-cpsat-horizon-num-ops"]
    assert parser.parse_args(disable + enable).cpsat_horizon_num_ops is True
    assert parser.parse_args(enable + disable).cpsat_horizon_num_ops is False
