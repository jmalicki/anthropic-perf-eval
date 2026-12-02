import multiprocessing

import pytest

from scripts.emission_packet_choice import propose


def test_solver_amortizes_setup_and_excludes_failed_counts():
    baseline = {"packet_groups": 0, "demand": {"load": 2000, "compute": 0, "flow": 0, "store": 0}}
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        assert pool.apply(propose, (32, [baseline])) == (32, 885)
        assert pool.apply(propose, (32, [baseline, {"packet_groups": 32, "scratch_exceeded": True}])) == (31, 889)


def test_measured_compute_cost_reverses_packet_preference():
    rows = [
        {"packet_groups": n, "demand": {"load": 2000 - 8 * n, "compute": 58000 + 2000 * n, "flow": 0, "store": 0}}
        for n in (0, 2, 8)
    ]
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        assert pool.apply(propose, (32, rows)) == (1, 1000)


def test_joint_choice_uses_freed_load_slots_to_avoid_arithmetic():
    from scripts.emission_packet_choice import _joint_propose

    # The tree change alone costs 10 cycles on loads. The larger packet
    # prefix removes that bottleneck while the new tree mix frees compute.
    trees = [{"load": 0, "compute": 0, "flow": 0, "store": 0}, {"load": 20, "compute": -1200, "flow": 0, "store": 0}]
    packets = [
        {"load": 2000, "compute": 60000, "flow": 0, "store": 0},
        {"load": 1990, "compute": 60000, "flow": 0, "store": 0},
        {"load": 1960, "compute": 60600, "flow": 0, "store": 0},
    ]
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        assert pool.apply(_joint_propose, (trees, packets, [])) == (1, 2, 990)
        assert pool.apply(_joint_propose, (trees, packets, [(1, 2)])) == (0, 1, 1000)


def test_paired_transfers_must_touch_two_distinct_rounds():
    from scripts.emission_packet_pairs import propose

    def delta(load):
        return {"load": load, "compute": 0, "flow": 0, "store": 0}

    terms = [(4, delta(-20)), (4, delta(-16)), (15, delta(-10))]
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        assert pool.apply(propose, (terms, [delta(0), delta(200), delta(220)], [])) == ([0, 2], 1, 85)


def test_seed_packet_options_reads_both_formats():
    from scripts.emission_packet_choice import seed_packet_options

    assert seed_packet_options(None) == {}
    assert seed_packet_options([["gather"]]) == {}
    assert seed_packet_options({"build_options": {"packet_groups": 7}}) == {"packet_groups": 7}
    assert seed_packet_options({"packet_groups": 0, "build_options": {"packet_groups": 7}}) == {"packet_groups": 0}


def test_preserve_packet_seed_even_if_zero_exceeds_scratch(monkeypatch):
    from scripts import emission_packet_choice as packets

    def measure(rows, options, count):
        if count == 0:
            return {"scratch_exceeded": True}
        return {
            "simulator_cycles": 970 if count == 2 else 999,
            "demand": {"load": 200, "compute": 600, "store": 80, "flow": 100},
        }

    monkeypatch.setattr(packets, "measure", measure)
    options, trace = packets.search([["gather"] * 4], {"packet_groups": 2}, budget=4)
    assert options["packet_groups"] == 2
    assert trace["seed_cycles"] == trace["best_cycles"] == 970
    assert trace["control_cycles"] is None
    assert sorted(row["packet_groups"] for row in trace["proposals"]) == list(range(5))


@pytest.mark.parametrize("values_only", [True, False])
def test_refine_preserves_joint_winner_when_paired_search_is_slower(tmp_path, monkeypatch, capsys, values_only):
    import json
    from types import SimpleNamespace
    import kernel_build_args
    from scripts import emission_packet_choice, emission_packet_pairs, emission_refine as refine
    from solver.emission_plan import expand_plan, plan_document

    base = refine.es.baseline_rows(refine.es.Context(select_bit_source="path"))
    chosen = [r[:] for r in base]
    chosen[4][0] = "bits"
    seed = tmp_path / "seed.json"
    out = tmp_path / "out.json"
    seed.write_text(json.dumps(plan_document(base, 10, build_options={"packet_groups": 3, "values_only": False})))
    counter = dict.fromkeys(refine.es.CATEGORIES, 0)
    monkeypatch.setattr(refine.es, "derive_table", lambda ctx: (SimpleNamespace(predict=lambda rows: counter), None))

    monkeypatch.setattr(
        refine.es, "load_or_calibrate", lambda ctx, path, tmp: SimpleNamespace(predict=lambda rows: counter)
    )

    def build_seed(**kwargs):
        assert kwargs["values_only"] is values_only
        assert kwargs["packet_groups"] == 3
        pause = {"flow": [("pause",)]}
        return [pause] + [{"alu": [("+", 1, 0, 0)]}] * 8 + [pause], {"budget_exceeded": False, "cycles": 8}

    monkeypatch.setattr(kernel_build_args, "build_kernel_with_args", build_seed)
    monkeypatch.setattr(
        emission_packet_choice,
        "search",
        lambda rows, opts, budget: (opts, {"seed_cycles": 10, "best_cycles": 10, "packet_groups": 3}),
    )
    monkeypatch.setattr(
        emission_packet_choice,
        "joint_search",
        lambda rows, opts, table, fixed, budget: (chosen, opts | {"packet_groups": 4}, {"best_cycles": 8}),
    )
    monkeypatch.setattr(
        emission_packet_pairs,
        "search",
        lambda rows, opts, table, fixed, per_scale: (base, opts | {"packet_groups": 5}, {"best_cycles": 9}),
    )

    def verify(opts, **kwargs):
        assert opts["values_only"] is values_only
        assert opts["packet_groups"] == 4
        return {
            "cycles": 8,
            "simulator_cycles": 8,
            "scheduled_cycles": 6,
            "empty_bundles": 0,
            "verified_shape": True,
            "cycle_format": 2,
        }

    monkeypatch.setattr(refine.pinned, "build", verify)
    refine.main(
        [
            "--seed-plan",
            str(seed),
            "--out",
            str(out),
            "--budget",
            "0",
            "--packet-budget",
            "1",
            "--joint-packet-budget",
            "1",
            "--paired-packet-proposals",
            "1",
        ]
        + ([] if values_only else ["--full-output"])
    )
    result = json.loads(out.read_text())
    # One cycle number in the ordinary output; the schedule length only behind the flag.
    printed = capsys.readouterr().out
    assert f"Validated 8 cycles. Wrote {out}" in printed and "schedul" not in printed
    refine.main(
        [
            "--seed-plan",
            str(seed),
            "--out",
            str(out),
            "--budget",
            "0",
            "--packet-budget",
            "1",
            "--joint-packet-budget",
            "1",
            "--paired-packet-proposals",
            "1",
            "--show-scheduled-cycles",
        ]
        + ([] if values_only else ["--full-output"])
    )
    assert "[diagnostic] 6 scheduled cycles + 2 pause bundles" in capsys.readouterr().out
    assert result["build_options"]["values_only"] is values_only
    assert result["build_options"]["packet_groups"] == result["packet_groups"] == 4
    assert expand_plan(result, 16, 32, 10) == chosen


def test_refine_replays_graded_seed_using_simulator_cycles(tmp_path, monkeypatch, capsys):
    """Replay does not recalibrate and carries the contract to validation and output."""
    import json
    from scripts import emission_refine as refine
    import kernel_build_args
    from problem import DebugInfo, Machine
    from solver.emission_plan import plan_document

    rows = refine.es.baseline_rows(refine.es.Context(select_bit_source="path"))
    seed, out, trace = (tmp_path / n for n in ("seed.json", "out.json", "trace.json"))
    seed.write_text(json.dumps(plan_document(rows, 10, build_options={"execution_contract": "graded"})))
    instrs = [{"load": [["const", 1, 7]]}, {}, {"alu": [["+", 2, 1, 1]]}]
    machine = Machine([], instrs, DebugInfo(scratch_map={}), n_cores=1)
    machine.enable_pause = False
    machine.run()
    assert machine.cycle == 2

    def build(**kwargs):
        assert kwargs["execution_contract"] == "graded"
        return instrs, {"budget_exceeded": False, "cycles": 3, "pause_bundles": 0, "pause_ops": 0}

    def verify(options, **kwargs):
        assert options["execution_contract"] == "graded"
        return {"simulator_cycles": machine.cycle}

    monkeypatch.setattr(kernel_build_args, "build_kernel_with_args", build)
    monkeypatch.setattr(refine.pinned, "build", verify)
    monkeypatch.setattr(refine.es, "load_or_calibrate", lambda *a: pytest.fail("replay must not recalibrate"))
    refine.main(["--seed-plan", str(seed), "--out", str(out), "--trace", str(trace), "--budget", "0"])
    assert json.loads(out.read_text())["build_options"]["execution_contract"] == "graded"
    assert json.loads(trace.read_text())[0]["simulator_cycles"] == machine.cycle
    assert f"Validated {machine.cycle} cycles" in capsys.readouterr().out
