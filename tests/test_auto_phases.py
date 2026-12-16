"""Ablate the early choices without installing a plan or importing a schedule."""

import argparse
import json

import pytest

from kernel_build_args import add_kernel_build_args, args_to_build_kwargs, build_kernel_with_args
from solver.auto_phases import candidates, screen


def args(*flags):
    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    parser.set_defaults(execution_contract="graded")  # generator CLI default
    return parser.parse_args(["--use-greedy", *flags])


def test_default_and_disabled_are_identical(tmp_path):
    baseline = args()
    disabled = args("--no-auto-phase1", "--auto-phase2", "--no-auto-phase2", "--no-auto-phase3")
    assert vars(baseline) == vars(disabled)
    paths = [tmp_path / f"{i}.json" for i in range(2)]
    tapes = []
    for options, path in zip((baseline, disabled), paths):
        tape, _ = build_kernel_with_args(
            options, rounds=3, batch_size=16, verbose=False, output_json=str(path), use_git_sha=False
        )
        tapes.append(tape)
        assert not any(k.startswith("auto_phase") for k in json.loads(path.read_text())["run_options"])
    assert tapes[0] == tapes[1]


def test_basic_cross_product_includes_original():
    options = args_to_build_kwargs(args(), use_git_sha=False)
    changes = list(candidates(options))
    assert changes[0] == {}
    keys = ("index_form", "merge_hash_stages", "cached_select", "select_bit_source", "greedy_priority")
    rows = {tuple((options | c)[k] for k in keys) for c in changes}
    assert len(changes) == len(rows) == 56
    assert ("mirrored", True, "bits-flow", "path", "wavefront") in rows
    assert ("zero-based", False, "mobius", "index", "fifo") in rows


@pytest.mark.parametrize("phase", [1, 2, 3])
def test_conflicts_are_explicit(phase):
    options = {f"auto_phase{phase}": True, "use_git_sha": False, "execution_contract": "graded"}
    assert args_to_build_kwargs(**options)["use_cpsat"]
    with pytest.raises(ValueError, match="other automatic"):
        args_to_build_kwargs(auto_joint_packet_portfolio=True, **options)
    with pytest.raises(ValueError, match="conflicts with --transform"):
        args_to_build_kwargs(use_greedy=True, transform=["pure-cse"], **options)
    with pytest.raises(ValueError, match="other automatic"):
        args_to_build_kwargs(use_greedy=True, auto_joint_packet_portfolio=True, **options)


def test_trial_failures_and_empty_bundles(monkeypatch):
    import scheduler_rs

    options = args_to_build_kwargs(args(), use_git_sha=False)
    issue = {"alu": [["+", 4, 0, 0]]}

    def build(**kwargs):
        assert kwargs["speculative_build"] and not kwargs["export_error_json"]
        assert kwargs["output_json"] is None and not kwargs["use_cpsat"]
        cache = kwargs["cached_select"]
        if cache == "bits":
            raise scheduler_rs.ScratchAllocationFailed("no space")
        if cache == "bits-flow":
            return [issue], {"budget_exceeded": True}
        tape = [issue, {}, {}] if cache == "mobius" else [issue, issue]
        return tape, {"cycles": len(tape), "peak_live": 10, "budget_exceeded": False}

    monkeypatch.setattr(scheduler_rs, "build_tick_tock_kernel_ssa", build)
    report = {}
    changes = [{}, {"cached_select": "bits"}, {"cached_select": "bits-flow"}, {"cached_select": "mobius"}]
    assert screen(options, changes, report) == 3
    assert [trial["cycles"] for trial in report["trials"]] == [2, None, None, 1]
    assert screen(options, [{}, {"index_form": "mirrored"}], report) == 0
    assert screen(options, changes[1:3], report) is None


def test_phase1_replays_selected_options(tmp_path):
    settings = dict(use_greedy=True, execution_contract="graded", rounds=4, batch_size=32)
    path = tmp_path / "winner.json"
    tape, _ = build_kernel_with_args(**settings, auto_phase1=True, verbose=False, output_json=str(path))
    saved = json.loads(path.read_text())["run_options"]
    report = saved["auto_phase1"]
    winner = report["trials"][report["selected"]]
    assert winner["cycles"] == min(t["cycles"] for t in report["trials"] if t["cycles"] is not None)
    assert all(saved[k] == v for k, v in winner["changes"].items())
    replay, _ = build_kernel_with_args(
        **settings, **winner["changes"], verbose=False, output_json=str(tmp_path / "replay.json")
    )
    assert tape == replay


@pytest.mark.deep
@pytest.mark.parametrize("phase", [2, 3])
def test_packet_phase_standalone(tmp_path, phase):
    from tests.test_packet_records import _replay
    from verification.kernel_dataflow import check, format_report

    settings = dict(forest_height=6, batch_size=104, rounds=7, use_greedy=True, execution_contract="graded")
    path = tmp_path / "packet.json"
    flag = f"auto_phase{phase}"
    tape, _ = build_kernel_with_args(**settings, **{flag: True}, verbose=False, output_json=str(path))
    schedule = json.loads(path.read_text())
    saved = schedule["run_options"]
    assert [key for key in saved if key.startswith("auto_phase")] == [flag]
    report = saved[flag]
    assert 0 < report["deterministic_time"] <= report["budget"] + 0.01
    assert report["proposals"]
    assert report["catalogue"][0]["name"] == "original"
    assert any("packet_records" in r["changes"] for r in report["catalogue"]) == (phase == 3)
    winner = report["trials"][report["selected"]]
    assert winner["cycles"] <= report["trials"][0]["cycles"]
    assert all(saved[k] == v for k, v in winner["changes"].items())
    _replay(tape, settings)
    proof = check(tape, schedule)
    assert proof.ok, format_report(proof)


def test_full_output_has_no_indices_lease(tmp_path):
    path = tmp_path / "both.json"
    build_kernel_with_args(
        args("--full-output", "--auto-phase2", "--auto-phase3"),
        rounds=5,
        batch_size=64,
        verbose=False,
        output_json=str(path),
    )
    saved = json.loads(path.read_text())["run_options"]
    for key in ("auto_phase2", "auto_phase3"):
        assert saved[key]["status"] == "NO_PACKETS"
        assert saved[key]["selected"] == 0
    assert not saved["values_only"]


@pytest.mark.deep
def test_compact_solver_uses_shared_setup_and_keeps_runner_up():
    # Child process so the Python and native OR-Tools libraries never share an interpreter.
    import subprocess
    import sys

    row = dict(
        lanes=6000,
        valu=100,
        alu=40,
        load=100,
        store=5,
        flow=30,
        select1=4,
        select2=0,
        constants=1,
        endpoint=96,
        bias_sites=0,
        groups=16,
    )
    rows = [row, dict(row, bias_sites=16), dict(row, load=250)]

    def solve(budget):
        run = subprocess.run(
            [sys.executable, "-m", "solver.early_choice"],
            input=json.dumps(dict(rows=rows, limit=2, budget=budget)),
            text=True,
            capture_output=True,
            check=True,
        )
        return json.loads(run.stdout)

    result = solve(1.0)
    assert [p["index"] for p in result["proposals"]] == [1, 0]
    assert result["proposals"][0]["full_bias"] == 16
    assert result["proposals"][0]["estimate"] == 99
    assert solve(1e-12)["proposals"] == []


@pytest.mark.parametrize("option", [{"auto_shortlist": 0}, {"auto_dtime": float("inf")}, {"auto_dtime": -1}])
def test_invalid_programmatic_search_budget(option):
    with pytest.raises(ValueError, match="--auto-"):
        args_to_build_kwargs(args("--auto-phase2"), use_git_sha=False, **option)


def test_phase3_uses_ordinary_source_and_retains_better_phase2(monkeypatch):
    import scheduler_rs
    from solver import early_packets

    calls = []

    def proposals(options, phase, limit, budget):
        calls.append((phase, limit, budget))
        assert options["packet_groups"] == 0
        return [{"packet_groups": phase}], {}

    def build(**kwargs):
        assert not kwargs["use_cpsat"]
        cost = {0: 8, 2: 5, 3: 7}[kwargs["packet_groups"]]
        tape = [{"alu": [["+", 4, 0, 0]]}] * cost
        return tape, dict(cycles=cost, budget_exceeded=False, peak_live=4, saved=json.loads(kwargs["run_options_json"]))

    monkeypatch.setattr(early_packets, "proposals", proposals)
    monkeypatch.setattr(scheduler_rs, "build_tick_tock_kernel_ssa", build)
    _, result = build_kernel_with_args(
        args("--auto-phase2", "--auto-phase3", "--auto-shortlist", "3", "--auto-dtime", "0.25"), use_git_sha=False
    )
    assert calls == [(2, 3, 0.25), (3, 3, 0.25)]
    assert result["cycles"] == 5
    assert result["saved"]["auto_phase2"]["selected"] == 1
    assert result["saved"]["auto_phase3"]["selected"] == 0
    assert result["saved"]["packet_groups"] == 2


def test_ablation_compares_executed_cycles(tmp_path, monkeypatch, capsys):
    from scripts.run_ablation import print_summary, run_arm

    monkeypatch.chdir(tmp_path)
    (tmp_path / "generate_ssa_kernel.py").write_text(
        "import sys, json\n"
        "from pathlib import Path\n"
        "enabled = '--auto-phase1' in sys.argv\n"
        "dest = Path(sys.argv[sys.argv.index('--output-json') + 1])\n"
        "dest.write_text(json.dumps({'total_cycles': 1088 if enabled else 2005}))\n"
        "print('  Cycles:', 1088 if enabled else 1990)\n"
        "sys.exit(int('--fail' in sys.argv))\n"
    )
    arms = [
        run_arm(str(i), flag, 16, 256, 1, "--use-greedy", quiet=True)
        for i, flag in enumerate(("", "--auto-phase1", "--fail"))
    ]
    assert [a["simulator_cycles"] for a in arms] == [1990, 1088, None]
    assert [a["makespan"] for a in arms] == [2005, 1088, 2005]
    print_summary(arms[:2])
    assert "-902 simulator cycles" in capsys.readouterr().out


def test_only_selected_program_gets_cpsat(monkeypatch, tmp_path):
    import scheduler_rs
    from solver import early_packets

    calls = []
    output = str(tmp_path / "winner.json")

    def proposals(options, phase, limit, budget):
        assert not options["use_cpsat"]
        assert not json.loads(options["run_options_json"])["use_cpsat"]
        assert options["packet_groups"] == 0
        assert budget == 0.25
        return [{"packet_groups": phase}], {"deterministic_time": 0.02}

    def build(**kwargs):
        calls.append(kwargs)
        if kwargs["use_cpsat"]:
            return [], {"cycles": 4}
        assert kwargs["speculative_build"] and kwargs["output_json"] is None
        assert kwargs["force_zero_gap"] is kwargs["enable_scratch_tightening"] is None
        assert kwargs["cpsat_tuning_json"] is kwargs["window_contract_json"] is None
        cost = {0: 8, 2: 5, 3: 7}[kwargs["packet_groups"]]
        return [{"alu": [["+", 4, 0, 0]]}] * cost, dict(cycles=cost, budget_exceeded=False, peak_live=4)

    monkeypatch.setattr(early_packets, "proposals", proposals)
    monkeypatch.setattr(scheduler_rs, "build_tick_tock_kernel_ssa", build)
    _, result = build_kernel_with_args(
        auto_phase2=True,
        auto_phase3=True,
        execution_contract="graded",
        use_git_sha=False,
        auto_dtime=0.25,
        cpsat_deterministic_time=12,
        cpsat_workers=3,
        force_zero_gap=True,
        output_json=output,
    )
    assert result["cycles"] == 4
    assert [c["use_cpsat"] for c in calls] == [False, False, False, False, True]
    final = calls[-1]
    assert final["packet_groups"] == 2 and final["output_json"] == output
    assert final["force_zero_gap"] and final["cpsat_deterministic_time"] == 12
    assert json.loads(final["cpsat_tuning_json"])["workers"] == 3
    saved = json.loads(final["run_options_json"])
    assert saved["use_cpsat"] and saved["cpsat_deterministic_time"] == 12
    assert saved["auto_phase2"]["selected"] == 1 and saved["auto_phase3"]["selected"] == 0
    assert saved["auto_phase3"]["trials"][0]["cycles"] == 5


def test_auto_hint_defaults_are_scoped():
    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)

    def settings(*flags):
        return args_to_build_kwargs(parser.parse_args(flags), use_git_sha=False)

    ordinary = settings()
    assert not ordinary["cpsat_split_shift_hint"] and not ordinary["cpsat_greedy_policy_bounds"]
    auto = settings("--auto-phase1")
    assert auto["cpsat_split_shift_hint"] and auto["cpsat_greedy_policy_bounds"]
    assert not settings("--auto-phase1", "--cpsat-greedy-bounds", "full")["cpsat_greedy_policy_bounds"]
    assert not settings("--auto-phase1", "--greedy-full-bounds")["cpsat_greedy_policy_bounds"]


@pytest.mark.deep
@pytest.mark.parametrize("shared", [False, True])
def test_selected_program_reaches_whole_kernel_solver(tmp_path, capfd, shared):
    from verification.kernel_dataflow import check, format_report

    path = tmp_path / "winner.json"
    tape, stats = build_kernel_with_args(
        forest_height=6,
        batch_size=104,
        rounds=7,
        execution_contract="graded",
        auto_phase1=True,
        auto_phase2=True,
        auto_phase3=True,
        auto_shared_shortlist=shared,
        cpsat_deterministic_time=1,
        cpsat_workers=1,
        output_json=str(path),
    )
    out, err = capfd.readouterr()
    log = out + err
    schedule = json.loads(path.read_text())
    saved = schedule["run_options"]
    assert saved["use_cpsat"] and saved["cpsat_greedy_bounds"] == "policy-only"
    assert saved["cpsat_split_shift_hint"]
    assert log.count("FULL KERNEL CP-SAT") == 1
    assert "The solution hint is complete and is feasible" in log
    report = saved["auto_shared_shortlist" if shared else "auto_phase3"]
    winner = report["trials"][report["selected"]]
    assert f"Before optimization: {winner['scheduled_cycles']} cycles" in log
    assert schedule["lb_scope"] == "emission"
    assert schedule["lb_cycles"] <= stats["cycles"] <= winner["scheduled_cycles"]
    if shared:
        assert "auto_phase2" not in saved and "auto_phase3" not in saved
        assert {r["family"] for r in report["catalogue"]} == {"original", "bands", "records"}
        assert 0 < report["deterministic_time"] <= report["budget"] + 0.01
        assert 0 < len(report["proposals"]) <= report["shortlist_limit"]
        covered = {0}
        for proposal in report["proposals"]:
            covered.update(proposal["trial_indices"])
        assert covered == set(range(len(report["trials"])))
    else:
        for phase in ("auto_phase2", "auto_phase3"):
            assert saved[phase]["proposals"] and saved[phase]["deterministic_time"] > 0
    proof = check(tape, schedule)
    assert proof.ok, format_report(proof)


@pytest.mark.parametrize("flags", [[], ["--auto-phase2"], ["--auto-phase3"]])
def test_shared_shortlist_requires_both_families(flags):
    with pytest.raises(ValueError, match="requires --auto-phase2 and --auto-phase3"):
        args_to_build_kwargs(args(*flags, "--auto-shared-shortlist"), use_git_sha=False)
    assert vars(args(*flags)) == vars(args(*flags, "--auto-shared-shortlist", "--no-auto-shared-shortlist"))


def test_shared_shortlist_one_budget_no_phase1(monkeypatch):
    from types import SimpleNamespace

    import scheduler_rs
    from solver import early_packets

    calls = []
    trials = []

    def offer(options, phase, folder, report):
        assert phase == "shared"
        yield "original", {}, 11, []
        yield "band", {"packet_groups": 1}, 8, []
        yield "chain", {"packet_records": [{"depth": 3}]}, 6, [(2, 0)]

    def solve(command, **kwargs):
        calls.append(json.loads(kwargs["input"]))
        result = dict(
            proposals=[dict(index=2, full_bias=1), dict(index=1, full_bias=0)],
            deterministic_time=0.125,
            status="OPTIMAL",
        )
        return SimpleNamespace(returncode=0, stdout=json.dumps(result))

    def build(**kwargs):
        if not kwargs.get("speculative_build"):
            return [], json.loads(kwargs["run_options_json"])
        assert not kwargs["use_cpsat"]
        trials.append(kwargs)
        # The best estimate need not give the best placement.
        cost = 4 if kwargs["packet_groups"] else 8
        return [{"alu": [["+", 4, 0, 0]]}] * cost, dict(cycles=cost, budget_exceeded=False, peak_live=4)

    monkeypatch.setattr(early_packets, "offer", offer)
    monkeypatch.setattr(early_packets, "profile", lambda graph, *_: {"endpoint": graph})
    monkeypatch.setattr(early_packets, "subprocess", SimpleNamespace(run=solve))
    monkeypatch.setattr(scheduler_rs, "build_tick_tock_kernel_ssa", build)
    _, saved = build_kernel_with_args(
        args(
            "--auto-phase2", "--auto-phase3", "--auto-shared-shortlist", "--auto-shortlist", "2", "--auto-dtime", "0.25"
        ),
        use_git_sha=False,
    )
    assert calls == [dict(rows=[{"endpoint": i} for i in (11, 8, 6)], limit=2, budget=0.25)]
    assert len(trials) == 4 and trials[2]["packet_address_full_bias_sites"] == [(2, 0)]
    report = saved["auto_shared_shortlist"]
    assert [p["trial_indices"] for p in report["proposals"]] == [[1, 2], [3]]
    assert report["selected"] == 3 and saved["packet_groups"] == 1
    assert not saved["use_cpsat"] and not saved["packet_records"]
