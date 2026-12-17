"""Tests for the CLI's derived build arguments and cycle reporting."""

import json
import os
import random
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import scheduler_rs  # noqa: E402
from generate_ssa_kernel import simulator_cycles  # noqa: E402
from kernel_build_args import args_to_build_kwargs, n_nodes_for_height  # noqa: E402
from problem import DebugInfo, Input, Machine, N_CORES, Tree, build_mem_image  # noqa: E402


@pytest.mark.parametrize("height", [1, 3, 10])
def test_n_nodes_matches_the_tree_the_harness_generates(height):
    """The CLI used to derive 2**height - 1 (1023 for height 10); the tree has 2**(height+1) - 1."""
    assert n_nodes_for_height(height) == len(Tree.generate(height).values)


def test_cli_kwargs_default_n_nodes_is_2047():
    kwargs = args_to_build_kwargs(None, use_greedy=True, use_git_sha=False)
    assert kwargs["forest_height"] == 10
    assert kwargs["n_nodes"] == 2047
    assert json.loads(kwargs["run_options_json"])["n_nodes"] == 2047
    assert args_to_build_kwargs(None, n_nodes=31, use_git_sha=False)["n_nodes"] == 31


def test_native_address_options_require_their_transforms_and_record_explicit_choices():
    import argparse

    from kernel_build_args import add_emission_args, emission_options

    parser = argparse.ArgumentParser()
    add_emission_args(parser)
    args = parser.parse_args([
        "--transform", "header-read", "--transform", "pointer-increments",
        "--pointer-immediate-limit", "4", "--retain-index-header-lane",
    ])
    kwargs = args_to_build_kwargs(args, use_greedy=True, use_git_sha=False)
    recorded = json.loads(kwargs["run_options_json"])
    assert kwargs["pointer_immediate_limit"] == recorded["pointer_immediate_limit"] == 4
    assert kwargs["retain_index_header_lane"] is recorded["retain_index_header_lane"] is True
    for options in (
        {"pointer_immediate_limit": 4},
        {"retain_index_header_lane": True},
        {"pointer_immediate_limit": -1, "transform": ["pointer-increments"]},
        {"retain_index_header_lane": 1, "transform": ["header-read"]},
        {"retain_index_header_lane": True, "transform": ["header-read", "header-read"]},
    ):
        with pytest.raises(ValueError, match=r"pointer_immediate_limit|retain_index_header_lane"):
            emission_options(options.get)


def test_explicit_values_only_rule_removes_emitted_stores(tmp_path):
    import argparse

    from generate_ssa_kernel import indices_unobserved_after_build
    from kernel_build_args import add_kernel_build_args, build_kernel_with_args

    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    args = parser.parse_args(["--transform", "values-only"])
    assert args_to_build_kwargs(args, use_git_sha=False)["values_only"] is False
    _, stats = build_kernel_with_args(
        forest_height=3, batch_size=16, rounds=2, transform=["values-only"],
        use_greedy=True, verbose=False, use_git_sha=False, output_json=str(tmp_path / "schedule.json"),
    )
    assert dict(stats["transform_sites"])["values-only"] == 2
    assert indices_unobserved_after_build(False, args.transform, stats)


def test_pure_cse_class_mask_from_plan_and_cli():
    import argparse

    from kernel_build_args import add_kernel_build_args

    plan = {
        "access": ["bits"] * 2,
        "pure_cse_classes": [0, 2],
        "pure_cse_signature": "pure-cse/1:test",
    }
    common = dict(forest_height=3, batch_size=8, rounds=2, emission_plan=plan, use_git_sha=False)
    disabled = args_to_build_kwargs(None, **common)
    assert disabled["pure_cse_classes"] is None
    assert disabled["pure_cse_signature"] is None

    planned = args_to_build_kwargs(None, transform=["pure-cse"], **common)
    assert planned["pure_cse_classes"] == [0, 2]
    assert planned["pure_cse_signature"] == "pure-cse/1:test"

    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    args = parser.parse_args(["--transform", "pure-cse", "--pure-cse-classes", "1",
                              "--pure-cse-signature", "pure-cse/1:override"])
    explicit = args_to_build_kwargs(args, **common)
    assert explicit["pure_cse_classes"] == [1]
    assert explicit["pure_cse_signature"] == "pure-cse/1:override"


def test_greedy_barriers_flag_reaches_kwargs_and_run_options():
    """--greedy-barriers defaults to 'round' and is passed to the binding and recorded."""
    import argparse

    from kernel_build_args import add_kernel_build_args

    default = args_to_build_kwargs(None, use_greedy=True, use_git_sha=False)
    assert default["greedy_barriers"] == "round"
    assert json.loads(default["run_options_json"])["greedy_barriers"] == "round"

    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    args = parser.parse_args(["--use-greedy", "--greedy-barriers", "none"])
    kwargs = args_to_build_kwargs(args, use_git_sha=False)
    assert kwargs["greedy_barriers"] == "none"
    assert json.loads(kwargs["run_options_json"])["greedy_barriers"] == "none"
    with pytest.raises(SystemExit):
        parser.parse_args(["--greedy-barriers", "sometimes"])


def test_greedy_priority_flags_reach_kwargs_and_run_options():
    """--greedy-priority and its two parameters default to fifo/12/16 and are passed on and recorded."""
    import argparse

    from kernel_build_args import add_kernel_build_args

    default = args_to_build_kwargs(None, use_greedy=True, use_git_sha=False)
    recorded = json.loads(default["run_options_json"])
    for where in (default, recorded):
        assert where["greedy_priority"] == "fifo"
        assert where["greedy_stagger_cycles"] == 12
        assert where["greedy_groups_in_flight"] == 16

    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    args = parser.parse_args(["--use-greedy", "--greedy-barriers", "none", "--greedy-priority", "wavefront",
                              "--greedy-stagger-cycles", "9", "--greedy-groups-in-flight", "0"])
    kwargs = args_to_build_kwargs(args, use_git_sha=False)
    recorded = json.loads(kwargs["run_options_json"])
    for where in (kwargs, recorded):
        assert where["greedy_priority"] == "wavefront"
        assert where["greedy_stagger_cycles"] == 9
        assert where["greedy_groups_in_flight"] == 0
    for bad in (["--greedy-priority", "lifo"], ["--greedy-stagger-cycles", "-1"],
                ["--greedy-groups-in-flight", "many"]):
        with pytest.raises(SystemExit):
            parser.parse_args(bad)


def test_greedy_justify_flag_reaches_kwargs_and_run_options():
    """--greedy-justify defaults to 0 (off) and is passed to the binding and recorded."""
    import argparse

    from kernel_build_args import add_kernel_build_args

    default = args_to_build_kwargs(None, use_greedy=True, use_git_sha=False)
    assert default["greedy_justify"] == 0
    assert json.loads(default["run_options_json"])["greedy_justify"] == 0

    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    kwargs = args_to_build_kwargs(parser.parse_args(["--use-greedy", "--greedy-justify", "10"]), use_git_sha=False)
    assert kwargs["greedy_justify"] == 10
    assert json.loads(kwargs["run_options_json"])["greedy_justify"] == 10
    with pytest.raises(SystemExit):
        parser.parse_args(["--greedy-justify", "-1"])


def test_greedy_split_shift_flag_reaches_kwargs_and_run_options():
    """--greedy-split-shift defaults to off and is passed to the binding and recorded."""
    import argparse

    from kernel_build_args import add_kernel_build_args

    default = args_to_build_kwargs(None, use_greedy=True, use_git_sha=False)
    assert default["greedy_split_shift"] is False
    assert json.loads(default["run_options_json"])["greedy_split_shift"] is False

    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    kwargs = args_to_build_kwargs(parser.parse_args(["--use-greedy", "--greedy-split-shift"]), use_git_sha=False)
    assert kwargs["greedy_split_shift"] is True
    assert json.loads(kwargs["run_options_json"])["greedy_split_shift"] is True

    # The CP-SAT hint for split shifts is a separate switch, off by default.
    assert default["cpsat_split_shift_hint"] is False
    assert kwargs["cpsat_split_shift_hint"] is False
    hinted = args_to_build_kwargs(
        parser.parse_args(["--greedy-split-shift", "--cpsat-split-shift-hint"]), use_git_sha=False)
    assert hinted["cpsat_split_shift_hint"] is True
    assert json.loads(hinted["run_options_json"])["cpsat_split_shift_hint"] is True


def test_cpsat_scratch_time_reaches_kwargs_and_run_options():
    """--cpsat-scratch-time defaults to phase, is passed on and recorded, and rejects other values."""
    import argparse

    from kernel_build_args import add_kernel_build_args

    default = args_to_build_kwargs(None, use_greedy=False, use_git_sha=False)
    assert default["cpsat_scratch_time"] == "phase"
    assert json.loads(default["run_options_json"])["cpsat_scratch_time"] == "phase"
    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    kwargs = args_to_build_kwargs(parser.parse_args(["--cpsat-scratch-time", "cycle"]), use_git_sha=False)
    assert kwargs["cpsat_scratch_time"] == "cycle"
    assert json.loads(kwargs["run_options_json"])["cpsat_scratch_time"] == "cycle"
    with pytest.raises(SystemExit):
        parser.parse_args(["--cpsat-scratch-time", "half"])


def test_pressure_threshold_flags_reach_kwargs_and_run_options():
    """The threshold overrides default to None (policy built-ins), headroom to 0; all are passed on and recorded."""
    import argparse

    from kernel_build_args import add_kernel_build_args

    names = ("pressure_soft_threshold", "pressure_critical_threshold", "pressure_inflation_threshold")
    default = args_to_build_kwargs(None, use_greedy=True, use_git_sha=False)
    recorded = json.loads(default["run_options_json"])
    for where in (default, recorded):
        assert all(where[name] is None for name in names)
        assert where["greedy_budget_headroom"] == 0

    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    args = parser.parse_args(["--use-greedy", "--pressure-soft-threshold", "0.9", "--pressure-critical-threshold", "1",
                              "--pressure-inflation-threshold", "0.95", "--greedy-budget-headroom", "16"])
    kwargs = args_to_build_kwargs(args, use_git_sha=False)
    recorded = json.loads(kwargs["run_options_json"])
    for where in (kwargs, recorded):
        assert [where[name] for name in names] == [0.9, 1.0, 0.95]
        assert where["greedy_budget_headroom"] == 16
    for bad in (["--pressure-inflation-threshold", "0"], ["--pressure-soft-threshold", "nan"],
                ["--greedy-budget-headroom", "-1"]):
        with pytest.raises(SystemExit):
            parser.parse_args(bad)


def test_scratch_model_reaches_kwargs_and_run_options():
    """--scratch-model defaults to words, is passed on and recorded, and rejects other values."""
    import argparse

    from kernel_build_args import add_kernel_build_args

    default = args_to_build_kwargs(None, use_greedy=True, use_git_sha=False)
    assert default["scratch_model"] == "words"
    assert json.loads(default["run_options_json"])["scratch_model"] == "words"

    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    kwargs = args_to_build_kwargs(parser.parse_args(["--use-greedy", "--scratch-model", "pools"]), use_git_sha=False)
    assert kwargs["scratch_model"] == "pools"
    assert json.loads(kwargs["run_options_json"])["scratch_model"] == "pools"
    with pytest.raises(SystemExit):
        parser.parse_args(["--scratch-model", "bytes"])


def _build(n_nodes, rounds=2, batch_size=16):
    instrs, stats = scheduler_rs.build_tick_tock_kernel_ssa(
        forest_height=10, n_nodes=n_nodes, batch_size=batch_size, rounds=rounds, verbose=False, use_cpsat=False)
    return json.loads(json.dumps(list(instrs))), stats


def test_n_nodes_does_not_change_the_schedule():
    """n_nodes is stored in the spec but emission keys off forest_height only."""
    a, stats_a = _build(2047)
    b, stats_b = _build(1023)
    assert stats_a["cycles"] == stats_b["cycles"]
    assert len(a) == len(b)
    assert [sorted((e, len(s)) for e, s in bundle.items()) for bundle in a] == \
           [sorted((e, len(s)) for e, s in bundle.items()) for bundle in b]


def test_simulator_cycles_matches_machine():
    """stats["cycles"] is the schedule length; the simulator counts bundles that contain an op,
    including the two pause bundles."""
    instrs, stats = _build(2047, rounds=2, batch_size=256)
    counted, empty = simulator_cycles(instrs)
    random.seed(123)
    forest = Tree.generate(10)
    mem = build_mem_image(forest, Input.generate(forest, 256, 2))
    machine = Machine(mem, instrs, DebugInfo(scratch_map={}), n_cores=N_CORES)
    machine.enable_pause = False
    machine.enable_debug = False
    machine.run()
    assert machine.cycle == counted
    assert len(instrs) == stats["cycles"] + 2, "schedule cycles plus the two pause bundles"
    assert counted == stats["cycles"] + 2 - empty
    assert empty == sum(1 for bundle in instrs if not bundle)


def _machine_cycles(module, instrs, enable_pause):
    """machine.cycle on `module`'s Machine, run as the harnesses run it: one run() per
    reference_kernel2 yield with pauses enabled (perf_takehome.py), one run() without
    (upstream submission tests)."""
    random.seed(123)
    forest = module.Tree.generate(10)
    mem = module.build_mem_image(forest, module.Input.generate(forest, 16, 2))
    machine = module.Machine(mem, instrs, module.DebugInfo(scratch_map={}), n_cores=module.N_CORES)
    machine.enable_pause = enable_pause
    machine.enable_debug = False
    for ref in module.reference_kernel2(mem):
        if enable_pause:
            machine.run()
    if not enable_pause:
        machine.run()
    assert machine.mem[ref[6]:ref[6] + 16] == ref[ref[6]:ref[6] + 16]
    return machine.cycle


def test_cycle_counts_is_what_both_simulators_count():
    """On the builder's kernel shape the cycle count (cycle_counts()["cycles"]) is machine.cycle on
    this repo's problem.py and on upstream's frozen_problem.py, with pauses enabled or not, and is
    the scheduled cycles plus the two pause bundles minus empty bundles (this kernel has one)."""
    import importlib.util

    from generate_ssa_kernel import PAUSE_BUNDLES, cycle_counts

    spec = importlib.util.spec_from_file_location(
        "frozen_problem", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                       "upstream", "tests", "frozen_problem.py"))
    frozen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(frozen)
    import problem

    instrs, stats = _build(2047)
    counts = cycle_counts(instrs, stats["cycles"])
    assert counts["verified_shape"] and counts["cycle_format"] == 2
    assert counts["scheduled_cycles"] == stats["cycles"]
    assert counts["empty_bundles"] >= 1, "the 2-round greedy schedule has an empty bundle: not always +2"
    assert counts["cycles"] == stats["cycles"] + PAUSE_BUNDLES - counts["empty_bundles"]
    for module in (problem, frozen):
        for enable_pause in (False, True):
            assert _machine_cycles(module, instrs, enable_pause) == counts["cycles"], (module, enable_pause)


def test_schedule_relation_is_asserted_only_on_the_verified_shape():
    """scheduled + 2 pause bundles is asserted only for one linear schedule between exactly one
    leading and one trailing pause bundle; other shapes are counted, not related to the schedule."""
    from generate_ssa_kernel import CycleAccountingError, cycle_counts, linear_pause_wrapped

    instrs, stats = _build(2047)
    with pytest.raises(CycleAccountingError, match="CYCLE COUNT MISMATCH"):
        cycle_counts(instrs, stats["cycles"] - 1)  # verified shape, wrong schedule length
    pause = {"flow": [["pause"]]}
    others = {
        "no trailing pause": instrs[:-1],
        "no pauses": instrs[1:-1],
        "a pause inside": instrs[:3] + [pause] + instrs[3:],
        "a halt inside": instrs[:3] + [{"flow": [["halt"]]}] + instrs[3:],
        "pause shares its bundle": [dict(instrs[1], flow=[["pause"]])] + instrs[2:],
    }
    for what, kernel in others.items():
        assert not linear_pause_wrapped(kernel), what
        counts = cycle_counts(kernel, stats["cycles"] - 7)  # no relation asserted, so no raise
        assert not counts["verified_shape"], what


def test_executed_count_mismatch_is_reported(capsys):
    """Off the verified shape the count is checked by execution: a halt inside the kernel makes
    the simulator count fewer cycles than the bundles, and validation reports it loudly."""
    from generate_ssa_kernel import CycleAccountingError, check_executed_cycles, validate_kernel

    instrs, _ = _build(2047)
    halted = instrs[:5] + [{"flow": [["halt"]]}] + instrs[5:]
    assert not validate_kernel(halted, 10, 16, 2, 123)
    capsys.readouterr()  # nonlinear code is rejected on output, not static length
    with pytest.raises(CycleAccountingError, match="CYCLE COUNT MISMATCH"):
        check_executed_cycles(3, instrs)
    assert validate_kernel(instrs, 10, 16, 2, 123)


@pytest.mark.parametrize("contract, pauses", [(None, 0), ("per-yield-wrapped", 2)])
def test_cli_prints_one_cycle_number(tmp_path, monkeypatch, capfd, contract, pauses):
    """generate_ssa_kernel.py prints one cycle number, the simulator count, and the speedup from
    it. The default (non -q) output keeps the schedule report's engine table, emitted ops and
    floor, but no line in scheduled cycles (schedule length, gap, round spans) and no bundle
    count; those appear only with --show-scheduled-cycles. capfd also sees the Rust log."""
    import re

    import generate_ssa_kernel

    monkeypatch.chdir(tmp_path)
    argv = ["generate_ssa_kernel.py", "--use-greedy", "--rounds", "2", "--batch-size", "16",
            "--validate", "--no-dataflow-check", "--save-kernel", "k.json"]
    if contract:
        argv += ["--execution-contract", contract]
    for quiet in (False, True):
        monkeypatch.setattr(sys, "argv", argv + (["-q"] if quiet else []))
        assert generate_ssa_kernel.main() == 0
        out = capfd.readouterr().out
        assert len(re.findall(r"^  Cycles: ", out, re.M)) == 1
        headline = int(re.search(r"^  Cycles: (\d+)$", out, re.M).group(1))
        instrs, _ = generate_ssa_kernel.load_kernel_from_json("k.json")
        assert headline == simulator_cycles(instrs)[0]
        assert generate_ssa_kernel.pause_op_count(instrs) == pauses
        assert f"Contract: execution {contract or 'graded'}, memory frame-preserving" in out
        assert f"Speedup: {generate_ssa_kernel.BASELINE / headline:.1f}x" in out
        assert "Instructions:" not in out and "Gap" not in out and "[diagnostic]" not in out and "!!" not in out
        assert "Capacity floor for this emission" in out or "Emission floor" in out
        if not quiet:
            assert "Engine   ops    cap  slots   util" in out and "Emitted:" in out
            assert re.search(r"^  Schedule: scheduler=", out, re.M)  # no schedule length in the header
            assert "Round  first" not in out and "scheduled cycles)" not in out.split("Results:")[1]
        # The only other figures in cycles are bounds (floors), labelled as such; no measured
        # count but the headline: every "<n> cycles" outside the floor/bound lines is the headline.
        measured = [int(n) for line in out.splitlines()
                    if not re.search(r"floor|bound|per cycle|schedule length|scheduled", line, re.I)
                    for n in re.findall(r"(\d+) cycles\b", line)]
        assert set(measured) <= {headline}, measured

    monkeypatch.setattr(sys, "argv", argv + ["--show-scheduled-cycles"])
    assert generate_ssa_kernel.main() == 0
    out = capfd.readouterr().out
    line = re.search(rf"\[diagnostic\] (\d+) bundles: (\d+) scheduled cycles \+ {pauses} pause bundles - (\d+) empty bundle", out)
    assert int(line.group(1)) == len(instrs) == int(line.group(2)) + pauses
    assert int(line.group(2)) + pauses - int(line.group(3)) == headline
    assert "Gap: achieved" in out and "Round  first" in out and "scheduled cycles)" in out


def test_relaxed_scratch_flags_reach_kwargs_and_run_options():
    """--scratch-budget-override and --no-scratch-constraint reach the binding and are recorded;
    by default the machine's 1536 words with the constraint."""
    import argparse

    from kernel_build_args import (
        DEFAULT_SCHEDULER_JSON,
        RELAXED_SCHEDULER_JSON,
        UNBOUNDED_SCRATCH_WORDS,
        add_kernel_build_args,
    )

    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    cases = [
        ([], 1536, True, False),
        (["--scratch-budget-override", "3072"], 3072, True, True),
        (["--no-scratch-constraint"], UNBOUNDED_SCRATCH_WORDS, False, True),
        (["--no-scratch-constraint", "--scratch-budget-override", "4096"], 4096, False, True),
        (["--scratch-budget-override", "1024"], 1024, True, False),
    ]
    for argv, size, constraint, relaxed in cases:
        kwargs = args_to_build_kwargs(parser.parse_args(["--use-greedy", *argv]), use_git_sha=False)
        recorded = json.loads(kwargs["run_options_json"])
        assert (kwargs["scratch_size"], kwargs["scratch_constraint"]) == (size, constraint), argv
        assert (recorded["scratch_size"], recorded["scratch_constraint"], recorded["relaxed_scratch"]) == \
            (size, constraint, relaxed), argv
        assert kwargs["output_json"] == (RELAXED_SCHEDULER_JSON if relaxed else DEFAULT_SCHEDULER_JSON), argv
    with pytest.raises(ValueError, match="a normal kernel/result path"):
        args_to_build_kwargs(None, scratch_constraint=False, output_json=DEFAULT_SCHEDULER_JSON)
    with pytest.raises(SystemExit):
        parser.parse_args(["--scratch-budget-override", "0"])


def test_relaxed_scratch_build_is_marked_and_kept_off_normal_paths(tmp_path, monkeypatch, capsys):
    """A relaxed-scratch build refuses normal kernel paths, prints the warning, saves a kernel
    marked as not valid on the machine, and validates it on a simulator with more scratch."""
    import generate_ssa_kernel

    monkeypatch.chdir(tmp_path)
    base = ["generate_ssa_kernel.py", "--use-greedy", "-q", "--forest-height", "5", "--batch-size", "64",
            "--rounds", "2", "--scratch-budget-override", "3072"]
    monkeypatch.setattr(sys, "argv", base + ["--save-kernel", "kernel_to_validate.json"])
    assert generate_ssa_kernel.main() == 2
    assert not (tmp_path / "kernel_to_validate.json").exists()

    monkeypatch.setattr(sys, "argv", base)
    assert generate_ssa_kernel.main() == 0
    out = capsys.readouterr().out
    assert "RELAXED SCRATCH" in out and "NOT valid on the real machine" in out
    saved = json.loads((tmp_path / "kernel_relaxed_scratch.json").read_text())
    assert saved["relaxed_scratch"]["valid_on_machine"] is False
    assert saved["relaxed_scratch"]["scratch_size"] >= 1536
    sched = json.loads((tmp_path / "scheduler_output_relaxed_scratch.json").read_text())
    assert sched["scratch_size"] == 3072 and sched["scratch_relaxed"] is True
    assert sched["run_options"]["relaxed_scratch"] is True

    monkeypatch.setattr(sys, "argv", ["generate_ssa_kernel.py", "--validate-only", "kernel_relaxed_scratch.json"])
    assert generate_ssa_kernel.main() == 0
    assert "RELAXED-SCRATCH kernel" in capsys.readouterr().out


def test_greedy_shift_policy_and_load_priority_flags():
    """--greedy-shift-policy, --greedy-shift-target and --greedy-load-priority default to the
    historical behaviour and are passed to the binding and recorded."""
    import argparse

    from kernel_build_args import add_kernel_build_args

    default = args_to_build_kwargs(None, use_greedy=True, use_git_sha=False)
    recorded = json.loads(default["run_options_json"])
    assert (default["greedy_shift_policy"], default["greedy_shift_target"], default["greedy_load_priority"]) == (
        "when-full", None, "key")
    assert (recorded["greedy_shift_policy"], recorded["greedy_load_priority"]) == ("when-full", "key")

    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    kwargs = args_to_build_kwargs(parser.parse_args(
        ["--use-greedy", "--greedy-shift-policy", "reserve-pace", "--greedy-shift-target", "1300",
         "--greedy-priority", "wavefront", "--greedy-load-priority", "final-last"]), use_git_sha=False)
    assert (kwargs["greedy_shift_policy"], kwargs["greedy_shift_target"], kwargs["greedy_load_priority"]) == (
        "reserve-pace", 1300, "final-last")
    assert json.loads(kwargs["run_options_json"])["greedy_load_priority"] == "final-last"
    with pytest.raises(SystemExit):
        parser.parse_args(["--greedy-load-priority", "nope"])


@pytest.mark.parametrize("argv, message", [
    (["--greedy-select-overflow-limit", "3"], "needs --greedy-select-overflow valu"),
    (["--greedy-flow-priority", "feeds-load-first"], "needs --greedy-priority wavefront"),
    (["--greedy-load-priority", "final-last"], "needs --greedy-priority wavefront"),
    (["--greedy-load-priority", "tail"], "needs --greedy-priority wavefront"),
    (["--greedy-select-overflow", "valu", "--select-choice", "fma"], "--select-choice fma owns"),
    (["--greedy-select-overflow", "valu", "--select-choice", "vselect"], "--select-choice vselect owns"),
    (["--greedy-select-overflow", "valu", "--select-choice-hint-pass"], "hint pass"),
    (["--greedy-select-overflow", "valu", "--hint-passes"], "hint pass"),
    (["--greedy-select-overflow", "valu", "--schedule-with-fixed-choices"],
     "--debug-ablation schedule-with-fixed-choices owns"),
])
def test_ignored_greedy_shape_combinations_are_errors(argv, message):
    """Options the greedy would silently ignore are rejected before anything is built (review
    of #76); the binding rejects the same combinations (Rust test
    test_check_greedy_shape_combinations)."""
    import argparse

    from kernel_build_args import add_kernel_build_args

    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    with pytest.raises(ValueError, match=message):
        args_to_build_kwargs(parser.parse_args(["--use-greedy", *argv]), use_git_sha=False)


@pytest.mark.parametrize("overflow", ["valu", "valu2"])
def test_valid_greedy_shape_combinations_are_accepted(overflow):
    import argparse

    from kernel_build_args import add_kernel_build_args

    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    kwargs = args_to_build_kwargs(parser.parse_args(
        ["--use-greedy", "--greedy-priority", "wavefront", "--greedy-flow-priority", "feeds-load-first",
         "--greedy-select-overflow", overflow, "--greedy-select-overflow-limit", "3"]), use_git_sha=False)
    assert (kwargs["greedy_flow_priority"], kwargs["greedy_select_overflow"], kwargs["greedy_select_overflow_limit"]) == (
        "feeds-load-first", overflow, 3)


def test_binding_accepts_valu2_overflow_limit():
    import scheduler_rs

    instrs, _ = scheduler_rs.build_tick_tock_kernel_ssa(
        forest_height=2, n_nodes=7, batch_size=8, rounds=1, verbose=False, use_cpsat=False,
        greedy_select_overflow="valu2", greedy_select_overflow_limit=3)
    assert instrs


@pytest.mark.parametrize("owner", [
    {"select_choice": "fma"},
    {"select_choice": "vselect"},
    {"enable_select_choice_hint_pass": True},
    {"enable_schedule_with_fixed_choices": True},
])
def test_binding_rejects_valu2_overflow_with_another_select_encoding_owner(owner):
    import scheduler_rs

    with pytest.raises(ValueError, match="greedy_select_overflow = 'valu2'.*owns the select encoding"):
        scheduler_rs.build_tick_tock_kernel_ssa(
            forest_height=2, n_nodes=7, batch_size=8, rounds=1, verbose=False, use_cpsat=False,
            greedy_select_overflow="valu2", **owner)


def test_binding_rejects_ignored_greedy_shape_combinations():
    """Direct binding calls get the same check as the CLI (Rust config::check_greedy_shape_combinations)."""
    import scheduler_rs

    with pytest.raises(ValueError, match="greedy_select_overflow_limit"):
        scheduler_rs.build_tick_tock_kernel_ssa(
            forest_height=2, n_nodes=7, batch_size=8, rounds=1, verbose=False, use_cpsat=False,
            greedy_select_overflow_limit=3)
    with pytest.raises(ValueError, match="greedy_flow_priority"):
        scheduler_rs.build_tick_tock_kernel_ssa(
            forest_height=2, n_nodes=7, batch_size=8, rounds=1, verbose=False, use_cpsat=False,
            greedy_flow_priority="feeds-load-first")
    with pytest.raises(ValueError, match="greedy_load_priority"):
        scheduler_rs.build_tick_tock_kernel_ssa(
            forest_height=2, n_nodes=7, batch_size=8, rounds=1, verbose=False, use_cpsat=False,
            greedy_load_priority="final-last")


def test_validate_only_ignores_a_values_only_transform(monkeypatch):
    """--validate-only builds nothing, so --transform values-only must not turn index validation
    off for a saved kernel; an explicit --values-only still does (the saved metadata decides
    otherwise)."""
    import generate_ssa_kernel

    seen = []
    monkeypatch.setattr(generate_ssa_kernel, "run_validate_only", lambda *a, values_only=False, **k: seen.append(values_only) or 0)
    for extra, expected in [(["--transform", "values-only"], None), (["--values-only"], True), (["--full-output"], False), ([], None)]:
        monkeypatch.setattr(sys, "argv", ["generate_ssa_kernel.py", "--validate-only", "k.json"] + extra)
        assert generate_ssa_kernel.main() == 0
        assert seen[-1] is expected, extra


@pytest.mark.parametrize("metadata,override,expected", [
    ({}, None, False),
    ({"values_only": False}, None, False),
    ({"values_only": True}, None, True),
    ({"values_only": True}, False, False),
    ({}, True, True),
])
def test_saved_contract_replay_uses_metadata_or_explicit_override(tmp_path, monkeypatch, metadata, override, expected):
    import generate_ssa_kernel

    kernel = tmp_path / "kernel.json"
    kernel.write_text(json.dumps({"instrs": [], **metadata}))
    seen = []
    monkeypatch.setattr(generate_ssa_kernel, "validate_kernel",
                        lambda *args, values_only, **kwargs: seen.append(values_only) or True)
    monkeypatch.setattr(generate_ssa_kernel, "check_memory_contract", lambda *args, **kwargs: True)
    assert generate_ssa_kernel.run_validate_only(kernel, 2, 8, 1, 123, values_only=override) == 0
    assert seen == [expected]


def test_cli_schedule_reports_discovered_selected_and_unavailable_lane_routes(monkeypatch, tmp_path):
    import generate_ssa_kernel

    def export(name, mode, ordinal=None, ordinals=None, late_cse=False):
        output = tmp_path / f"{name}.json"
        argv = [
            "generate_ssa_kernel.py", "--use-greedy", "-q",
            "--forest-height", "4", "--batch-size", "32", "--rounds", "5",
            "--shallow-packet-groups", "4", "--index-form", "mirrored",
            "--no-validate", "--no-dataflow-check", "--output-json", str(output),
        ]
        if mode:
            argv.extend(["--transform", mode])
        if late_cse:
            argv.extend(["--transform", "late-pure-cse"])
        if ordinal is not None:
            argv.extend(["--route-lane-site", str(ordinal)])
        if ordinals is not None:
            argv.extend(["--route-lane-sites", *map(str, ordinals)])
        monkeypatch.setattr(sys, "argv", argv)
        generate_ssa_kernel.main()
        return json.loads(output.read_text())

    baseline = export("baseline", None)
    assert "route_lane_report" not in baseline
    discovered = export("discovered", "route-lanes-bank-sites")["route_lane_report"]
    candidates = discovered["candidates"]
    assert len(candidates) == 4
    assert all(round_number == 4 for _, round_number, _ in candidates)
    assert discovered == {
        "discover": True, "candidates": candidates, "requested": None,
        "selected": None, "selected_source": None, "refused": None,
    }

    selected = export("selected", "route-lanes-bank-one", 2)["route_lane_report"]
    assert selected == {
        "discover": False, "candidates": candidates, "requested": 2,
        "selected": 2, "selected_source": candidates[2], "refused": None,
    }

    unavailable = export("unavailable", "route-lanes-bank-one", 8)["route_lane_report"]
    assert unavailable == {
        "discover": False, "candidates": candidates, "requested": 8,
        "selected": None, "selected_source": None, "refused": "site 8 is unavailable",
    }

    discovery = export("scratch_discovery", "route-lanes-scratch-one", ordinals=[])
    catalog = discovery["route_lane_report"]
    assert catalog["discover"]
    assert catalog["requested_sites"] == catalog["selected_sites"] == []
    assert catalog["selected_sources"] == []
    assert catalog["refused"] is None
    assert discovery["total_ops"] == baseline["total_ops"]

    subset = export("scratch_subset", "route-lanes-scratch-one", ordinals=[2, 0])
    applied = subset["route_lane_report"]
    assert applied["candidates"] == catalog["candidates"]
    assert applied["requested_sites"] == [2, 0]
    assert applied["selected_sites"] == [0, 2]
    assert applied["selected_sources"] == [catalog["candidates"][i] for i in (0, 2)]
    assert applied["refused"] is None

    late_single = export("late_single", "route-lanes-bank-one", 2, late_cse=True)
    assert late_single["route_lane_report"] == selected
    late_subset = export("late_subset", "route-lanes-scratch-one", ordinals=[2, 0], late_cse=True)
    assert late_subset["route_lane_report"] == applied

    invalid = export("scratch_invalid", "route-lanes-scratch-one", ordinals=[0, 8])
    assert invalid["route_lane_report"]["refused"] == "site 8 is unavailable"
    assert invalid["route_lane_report"]["selected_sites"] == []
    assert invalid["total_ops"] == baseline["total_ops"]


def test_no_pause_kernel_is_two_cycles_shorter_and_validates():
    """emit_pauses=False drops the leading and trailing pause bundles: the same schedule, 2 fewer
    simulator cycles on both simulators, validated and dataflow-proved; the default and the
    enable_pause=True debug path are unchanged."""
    import importlib.util

    from generate_ssa_kernel import cycle_counts, validate_kernel
    from verification import kernel_dataflow

    def build(emit_pauses):
        instrs, stats = scheduler_rs.build_tick_tock_kernel_ssa(
            forest_height=10, n_nodes=2047, batch_size=16, rounds=2, verbose=False, use_cpsat=False,
            emit_pauses=emit_pauses, output_json=f"/tmp/no_pause_test_{emit_pauses}.json")
        return json.loads(json.dumps(list(instrs))), stats

    paused, paused_stats = build(True)
    bare, bare_stats = build(False)
    assert paused_stats["emit_pauses"] is True and bare_stats["emit_pauses"] is False
    assert paused_stats["cycles"] == bare_stats["cycles"]
    assert bare == paused[1:-1]
    assert not any("pause" in [s[0] for s in b.get("flow", [])] for b in bare)

    paused_counts = cycle_counts(paused, paused_stats["cycles"], pause_bundles=paused_stats["pause_bundles"])
    bare_counts = cycle_counts(bare, bare_stats["cycles"], pause_bundles=bare_stats["pause_bundles"])
    assert paused_counts["pause_bundles"] == 2 and bare_counts["pause_bundles"] == 0
    assert bare_counts["verified_shape"] and bare_counts["cycles"] == bare_stats["cycles"] - bare_counts["empty_bundles"]
    assert paused_counts["cycles"] - bare_counts["cycles"] == 2

    spec = importlib.util.spec_from_file_location(
        "frozen_problem", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                       "upstream", "tests", "frozen_problem.py"))
    frozen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(frozen)
    import problem

    for module in (problem, frozen):
        assert _machine_cycles(module, bare, False) == bare_counts["cycles"], module
        assert _machine_cycles(module, paused, False) == paused_counts["cycles"], module
        # The enable_pause=True debug harness still steps a paused kernel through the yields.
        assert _machine_cycles(module, paused, True) == paused_counts["cycles"], module
    assert validate_kernel(bare, 10, 16, 2, 123, values_only=True)

    for instrs, path in ((paused, "/tmp/no_pause_test_True.json"), (bare, "/tmp/no_pause_test_False.json")):
        with open(path) as f:
            sched = json.load(f)
        assert kernel_dataflow.check(instrs, sched).ok, path


def test_no_pause_kernel_breaks_the_per_yield_debug_harness():
    """The pauses are a contract with reference_kernel2's two yields: with enable_pause=True and one
    run() per yield (perf_takehome / test_optimized style), the default kernel matches the
    reference memory at the first yield and a --no-pause kernel does not (it has run to the end).
    The CLI defaults to graded, while the checkpoint harness requests pauses."""
    import problem

    def first_yield_matches(instrs):
        random.seed(123)
        forest = problem.Tree.generate(10)
        mem = problem.build_mem_image(forest, problem.Input.generate(forest, 16, 2))
        machine = problem.Machine(mem, instrs, problem.DebugInfo(scratch_map={}), n_cores=problem.N_CORES)
        machine.enable_pause = True
        machine.enable_debug = False
        ref = next(iter(problem.reference_kernel2(mem)))  # memory at the first yield
        machine.run()
        return machine.mem[:len(ref)] == ref[:len(ref)]

    for emit_pauses, expect in ((True, True), (False, False)):
        instrs, _ = scheduler_rs.build_tick_tock_kernel_ssa(
            forest_height=10, n_nodes=2047, batch_size=16, rounds=2, verbose=False, use_cpsat=False,
            emit_pauses=emit_pauses)
        assert first_yield_matches(json.loads(json.dumps(list(instrs)))) is expect, emit_pauses


def test_per_yield_contract_places_pauses_and_passes_the_per_yield_harness():
    """execution_contract="per-yield": one pause, in a bundle before the first store (standalone only
    without a free flow slot); the per-yield harness
    (one run() per reference_kernel2 yield, memory compared at each) passes on both simulators,
    graded runs pass, the kernel is dataflow-proved, and accounting is scheduled + standalone pauses."""
    import importlib.util

    from generate_ssa_kernel import cycle_counts, validate_kernel
    from verification import kernel_dataflow

    spec = importlib.util.spec_from_file_location(
        "frozen_problem", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                       "upstream", "tests", "frozen_problem.py"))
    frozen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(frozen)
    import problem

    def per_yield_ok(module, instrs):
        random.seed(123)
        forest = module.Tree.generate(10)
        mem = module.build_mem_image(forest, module.Input.generate(forest, 16, 2))
        machine = module.Machine(mem, instrs, module.DebugInfo(scratch_map={}), n_cores=module.N_CORES)
        machine.enable_pause = True
        machine.enable_debug = False
        for i, ref in enumerate(module.reference_kernel2(mem)):
            machine.run()
            vp = ref[6]  # values only: the default build does not store the final indices
            if machine.mem[vp:vp + 16] != ref[vp:vp + 16]:
                return False
        return True

    builds = {}
    for contract in ("per-yield-wrapped", "per-yield", "per-yield-postpass", "graded"):
        path = f"/tmp/contract_test_{contract}.json"
        instrs, stats = scheduler_rs.build_tick_tock_kernel_ssa(
            forest_height=10, n_nodes=2047, batch_size=16, rounds=2, verbose=False, use_cpsat=False,
            execution_contract=contract, output_json=path)
        builds[contract] = (json.loads(json.dumps(list(instrs))), stats, path)
        assert stats["execution_contract"] == contract
    for contract, (instrs, stats, path) in builds.items():
        counts = cycle_counts(instrs, stats["cycles"], pause_bundles=stats["pause_bundles"], pause_ops=stats["pause_ops"])
        assert counts["verified_shape"], contract
        assert counts["cycles"] == stats["cycles"] + stats["pause_bundles"] - counts["empty_bundles"]
        with open(path) as f:
            assert kernel_dataflow.check(instrs, json.load(f)).ok, contract
        assert validate_kernel(instrs, 10, 16, 2, 123, values_only=True), contract
        for module in (problem, frozen):
            assert per_yield_ok(module, instrs) is (contract != "graded"), (contract, module.__name__)
    pause_slots = lambda ins: [(i, s) for i, b in enumerate(ins) for s in b.get("flow", []) if s[0] == "pause"]
    assert pause_slots(builds["graded"][0]) == []
    instrs, stats, _ = builds["per-yield"]
    stores = [i for i, b in enumerate(instrs) if b.get("store")]
    (p0, _), = pause_slots(instrs)  # one pause serves both yields: run #2 runs to the program end
    assert p0 < stores[0], "pause 0 must precede the first store: a co-issued store would be observed"
    assert stats["pause_bundles"] == 0 and stats["pause_ops"] == 1  # the pause is an op of the schedule
    assert builds["per-yield"][1]["cycles"] <= builds["per-yield-postpass"][1]["cycles"]

    # Negative controls: the harness is sensitive to the placement. A pause moved into the bundle
    # of the first store (its store commits before the observation) or after it fails.
    for target in (stores[0], stores[0] + 1):
        moved = [{e: [s for s in sl if s[0] != "pause"] for e, sl in b.items()} for b in instrs]
        moved[target].setdefault("flow", []).append(["pause"])
        for module in (problem, frozen):
            assert per_yield_ok(module, moved) is False, (target, module.__name__)


def test_per_yield_pause_op_edges_and_report_agree_with_the_simulator(tmp_path):
    """The pause is an SSA op: every store has a memory edge from it and issues at least one cycle
    after it, no load has one, and schedule_report's simulator count equals machine.cycle under
    each contract (the in-scheduler pause adds no bundle). Scope: the pause precedes EVERY store
    (a safe superset of the stores that may write the compared values and indices)."""
    from scripts import schedule_report as sr

    for contract, pauses in (("per-yield-wrapped", 0), ("graded", 0), ("per-yield", 1)):
        path = tmp_path / f"{contract}.json"
        instrs, stats = scheduler_rs.build_tick_tock_kernel_ssa(
            forest_height=10, n_nodes=2047, batch_size=16, rounds=2, verbose=False, use_cpsat=False,
            execution_contract=contract, output_json=str(path),
            run_options_json=json.dumps({"execution_contract": contract, "rounds": 2, "batch_size": 16}))
        sched = json.loads(path.read_text())
        ops = sched["ssa_ops"]
        pause_ops = [o for o in ops if o["opcode"] == "pause"]
        assert len(pause_ops) == pauses
        report = sr.analyze(sched)
        simulator = _machine_cycles(__import__("problem"), json.loads(json.dumps(list(instrs))), False)
        assert report["run"]["simulator_cycles"] == simulator, contract
        if pauses:
            pid = pause_ops[0]["id"]
            for o in ops:
                from_pause = [d for d in o.get("mem_deps", []) if d["source"] == pid]
                if o["opcode"] in ("store", "vstore"):
                    assert from_pause and o["cycle"] >= pause_ops[0]["cycle"] + 1, o["id"]
                else:
                    assert not from_pause, o["opcode"]


def test_default_kernel_digest_and_pause_accounting_in_an_empty_bundle():
    """The default 2-round / batch-16 kernel is byte-identical to the build before the pause op
    existed (digest pinned; the 902 plan was compared with cmp as well), and a per-yield pause that
    lands alone in a bundle is a scheduled cycle, not an extra pause bundle."""
    import hashlib

    from generate_ssa_kernel import cycle_counts

    instrs, stats = scheduler_rs.build_tick_tock_kernel_ssa(
        forest_height=10, n_nodes=2047, batch_size=16, rounds=2, verbose=False, use_cpsat=False)
    kernel = json.loads(json.dumps(list(instrs)))
    digest = hashlib.sha256(json.dumps(kernel, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert digest == "c7cb952c5a405e029034c060293c36409e749b09f840dd7de4dec5a50c7beefe"
    assert stats["cycles"] == 42

    bare = kernel[1:-1]
    alone = [{"flow": [["pause"]]}] + [b for b in bare[1:]]  # pause alone in bundle 0 (a scheduled cycle)
    counts = cycle_counts(alone, len(alone), pause_bundles=0, pause_ops=1)
    assert counts["verified_shape"] and counts["cycles"] == len(alone) - counts["empty_bundles"]


@pytest.mark.parametrize("contract", ["per-yield-wrapped", "graded", "per-yield", "per-yield-postpass"])
def test_report_matches_the_simulator_for_direct_binding_callers(tmp_path, contract):
    """A direct caller of the binding passes no run_options_json: the JSON still records the build's
    execution contract and pause bundles, so schedule_report's simulator count is machine.cycle."""
    from scripts import schedule_report as sr

    path = tmp_path / "s.json"
    instrs, _ = scheduler_rs.build_tick_tock_kernel_ssa(
        forest_height=10, n_nodes=2047, batch_size=16, rounds=2, verbose=False, use_cpsat=False,
        execution_contract=contract, output_json=str(path))
    opts = json.loads(path.read_text())["run_options"]
    assert opts["execution_contract"] == contract and "pause_bundles" in opts and "pause_ops" in opts
    run = sr.analyze(json.loads(path.read_text()))["run"]
    assert run["simulator_cycles_exact"]
    import problem
    assert run["simulator_cycles"] == _machine_cycles(problem, json.loads(json.dumps(list(instrs))), False)


def test_memory_contract_is_recorded_in_run_options():
    """--memory-contract (solver/memory_contract): default frame-preserving, explicit flag,
    else the emission plan's field."""
    import argparse

    from kernel_build_args import add_kernel_build_args, resolve_memory_contract
    from solver.memory_contract import MemoryContract

    default = json.loads(args_to_build_kwargs(None, use_greedy=True, use_git_sha=False)["run_options_json"])
    assert MemoryContract.parse(default["memory_contract"]).rules == MemoryContract.parse(None).rules
    assert default["memory_contract"]["observation"] == "final+yields"  # per-yield-wrapped pauses
    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    args = parser.parse_args(["--use-greedy", "--memory-contract", "graded"])
    graded = json.loads(args_to_build_kwargs(args, use_git_sha=False)["run_options_json"])["memory_contract"]
    assert MemoryContract.parse(graded).rules == MemoryContract.preset("graded").rules
    assert json.loads(args_to_build_kwargs(args, use_git_sha=False)["memory_contract"]) == graded
    plan = {"memory_contract": "frame-preserving,tree=may-overwrite"}
    assert resolve_memory_contract(None, plan).rule("tree").final == "may-overwrite"
    assert resolve_memory_contract("graded", plan) == MemoryContract.preset("graded")


@pytest.mark.parametrize(
    "rule,prefix,sites",
    [
        ("early-branch-bit", None, []),
        ("early-select-bit", None, [(0, 0), (1, 0)]),
        ("early-select-bit", [0, 1, 0], [(1, 0)]),
        ("early-select-bit", [0, 0, 0], []),
    ],
)
def test_early_select_bit_pipeline_for_cached_prefix(rule, prefix, sites):
    from kernel_build_args import build_kernel_with_args
    from solver.count_bounds.replay import simulate_samples

    shape = {"forest_height": 10, "batch_size": 8, "rounds": 3, "values_only": True}
    tape, stats = build_kernel_with_args(
        **shape,
        merge_hash_stages=True,
        index_form="mirrored",
        cached_select="bits-flow",
        select_bit_source="path",
        transform=[rule],
        early_branch_bit_groups=prefix,
        use_greedy=True,
        use_git_sha=False,
        verbose=False,
    )
    assert dict(stats["transform_sites"])[rule] == len(sites)
    assert stats["early_branch_bit_sites"] == sites
    simulate_samples({**shape, "instrs": tape}, index_store_words=0)
