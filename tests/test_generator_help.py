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
    assert "--hint-passes" in full and "--cpsat-makespan-interval" in full and "--no-cse-groups" in full
    assert "--hint-passes" not in common
    for output in (common, full):
        assert "--debug-ablation NAME" in output
        assert "--bulk-move" not in output and "--force-broadcast-reload" not in output
        assert "disable-makespan-floor" not in output

    experiments = show("--debug-ablation", "help")
    assert "disable-makespan-floor" in experiments and "disable-issue-flow" in experiments
    assert "no-scratch-constraint" in experiments and "invalid on the real machine" in experiments


@pytest.fixture
def parser():
    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    return parser


@pytest.mark.parametrize(
    "name",
    [
        "force-broadcast-reload",
        "no-cpsat-compact-precedence",
        "cpsat-scratch-cycle",
        "enable-scratch-tightening",
        "precedence-neutral-horizon",
        "greedy-full-bounds",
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


def test_compiler_and_solver_ablations_compose(parser):
    args = parser.parse_args(
        [
            "--hint-passes",
            "--debug-ablation",
            "disable-makespan-floor",
            "--debug-ablation",
            "enable-scratch-tightening",
            "--debug-ablation",
            "disable-issue-windows",
            "--debug-ablation",
            "no-cpsat-compact-precedence",
            "--debug-ablation",
            "cpsat-scratch-cycle",
            "--debug-ablation",
            "no-verify-scratch-conflict",
        ]
    )
    kwargs = args_to_build_kwargs(args, use_git_sha=False)
    tuning = json.loads(kwargs["cpsat_tuning_json"])
    assert tuning == {
        "debug_ablation": ["disable-makespan-floor", "disable-issue-windows"],
        "compact_precedence": False,
    }
    recorded = json.loads(kwargs["run_options_json"])
    assert recorded["cpsat_tuning"]["debug_ablation"] == tuning["debug_ablation"]
    assert kwargs["enable_scratch_tightening"] is recorded["enable_scratch_tightening"] is True
    assert kwargs["verify_same_cycle_scratch"] is recorded["verify_same_cycle_scratch"] is False
    for field in ("enable_const_choice_hint_pass", "enable_select_choice_hint_pass", "enable_valu_shift_hint_pass"):
        assert kwargs[field] is recorded[field] is True
    assert kwargs["cpsat_scratch_time"] == recorded["cpsat_scratch_time"] == "cycle"


def test_debug_ablation_uses_normal_validation_and_override_order(parser):
    args = parser.parse_args(["--debug-ablation", "force-broadcast-reload"])
    with pytest.raises(ValueError, match="requires a positive broadcast_reload_limit"):
        args_to_build_kwargs(args, use_git_sha=False)
    enable = ["--cpsat-compact-precedence"]
    disable = ["--debug-ablation", "no-cpsat-compact-precedence"]
    assert parser.parse_args(disable + enable).cpsat_compact_precedence is True
    assert parser.parse_args(enable + disable).cpsat_compact_precedence is False
