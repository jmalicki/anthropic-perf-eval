"""Pure-Python checks of the round-prefix helpers (no build, no OR-Tools)."""

from scripts.research import prefix_native as pn
from scripts.research import prefix_slice as ps


def test_truncated_recipe_fits_the_shape():
    opts = pn.truncated_recipe(groups=4, rounds=3)
    for key, value in opts.items():
        if key.endswith("_prefix"):
            assert len(value) == 3 and max(value) <= 4, key
    assert not any(k.startswith("packet_") for k in opts)  # below 8 rounds the packet band is never visited
    assert "affine-packet-address" not in opts["transform"]
    assert "shallow_packet_groups" not in opts  # no complete D3/D4 visit in 3 rounds


def test_truncated_plan_is_cut_from_the_expanded_plan():
    plan = pn.truncated_plan(groups=2, rounds=4)
    assert plan["rounds"] == 4 and plan["groups"] == 2
    assert len(plan["access"]) == 4 and all(len(row) == 2 for row in plan["access"])


def test_store_ops_capture_then_store():
    # Group 0 from one contiguous vector; group 1 from scattered words: per-lane captures.
    live = {i: 100 + i for i in range(8)} | {8 + i: 300 + 3 * i for i in range(8)}
    head, captures, stores = ps.store_ops(live, 2, 0xB55A4F09, set(range(0, 400)), {0: True, 1: False})
    assert [lane for lane, _ in captures[0]] == [None]
    assert [lane for lane, _ in captures[1]] == list(range(8))
    for g in (0, 1):
        assert list(stores[g][-1]) == ["store"] and stores[g][-1]["store"][0][0] == "vstore"
    assert any("vbroadcast" in str(b) for b in head)


def test_prefix_native_row_uses_the_selected_solver_settings(tmp_path, monkeypatch):
    from dataclasses import asdict

    from scripts import reduced_ladder

    def build(groups, rounds, variant, out, solver):
        assert (groups, rounds, variant) == (1, 3, "recipe891")
        assert solver.build_overrides()["disable_cpsat_constraints"] == "capacity_load"
        assert solver.build_overrides()["cpsat_symmetry_rows"] == "none"
        assert solver.build_overrides()["cpsat_time_limit"] == 300
        (out / "h10-b8-r3-recipe891.kernel.json").write_text('{"instrs": []}')
        return {"proved": True}

    monkeypatch.setattr(pn, "build", build)
    solver = reduced_ladder.NativeCpsat(10, symmetry_rows="none", disable="capacity_load", time_limit=300)
    row = reduced_ladder.prefix_native_row(1, 3, "recipe891", str(tmp_path), asdict(solver))
    assert row == {"proved": True, "instrs": [], "kernel": str(tmp_path / "h10-b8-r3-recipe891.kernel.json")}


def test_fixed_instruction_control_checks_exact_identity_and_replay(monkeypatch):
    import pytest

    from scripts.research import fixed_instruction_control as fixed, prefix_fixed_reference as prefix_fixed

    tape = {"forest_height": 1, "batch_size": 8, "rounds": 2}
    original = [{"load": [["const", 1, 0]]}, {"load": [["const", 2, 0]]}]

    def solve(graph, hint, budget, time_limit, **kwargs):
        assert (hint, budget, kwargs["workers"], kwargs["seed"], kwargs["valu_shift"]) == ([0, 0], 10.0, 4, 0, False)
        return hint, set(), dict(status="OPTIMAL", objective=1, bound=1, deterministic_time=0.01, hit_wall_clock=False)

    replayed = []

    def replay(replay_tape, bundles, groups, rounds, seeds):
        assert (replay_tape, groups, rounds, seeds) == (tape, 1, 1, tuple(range(20_000, 20_064)))
        replayed.append(bundles)
        return 1

    monkeypatch.setattr(fixed, "cpsat", solve)
    monkeypatch.setattr(prefix_fixed, "check", replay)
    result = prefix_fixed.measure(tape, original, 1, 1, 10.0)
    assert (result["instruction_identity"], result["graph_checked"], result["replay_checked"]) == (True, True, True)
    assert replayed == [[{"load": [["const", 1, 0], ["const", 2, 0]]}]]
    for changed in (
        [{"load": [["const", 1, 0], ["const", 1, 0]]}],
        [{"load": [["const", 1, 0]]}, {"valu": [["const", 2, 0]]}],
        [{"load": [["const", 1, 0]]}, {"load": [["const", 2, 1]]}],
    ):
        with pytest.raises(ValueError, match="changed the tape"):
            prefix_fixed.verify(tape, original, result | {"bundles": changed}, 1, 1)
    assert len(replayed) == 1


def test_fixed_prefix_replay_rejects_same_instructions_with_changed_behavior():
    import pytest

    from scripts.research import prefix_fixed_reference as prefix_fixed

    tape = {"forest_height": 1, "batch_size": 8, "rounds": 2}
    original = [
        {"load": [["const", 1, 6]]},
        {"load": [["load", 2, 1]]},
        {"load": [["vload", 16, 2]]},
        {"store": [["vstore", 2, 16]]},
    ]
    result = dict(bundles=original, objective=4, bound=4)
    assert prefix_fixed.verify(tape, original, result, 1, 0) == 4
    changed = original[:2] + original[2:][::-1]
    with pytest.raises(ValueError, match="stored values .* differ"):
        prefix_fixed.verify(tape, original, result | {"bundles": changed}, 1, 0)


def test_cached_prefix_keeps_and_rechecks_both_executable_solve_arms(tmp_path, monkeypatch):
    import json
    from pathlib import Path

    from scripts import reduced_ladder
    from scripts.research import prefix_fixed_reference as fixed

    tape = tmp_path / "donor.json"
    tape.write_text(json.dumps(dict(forest_height=10, batch_size=256, rounds=16, instrs=[])))
    bundles = [{"load": [["const", 1, 0]]}]
    shifted_row = dict(
        original=dict(cycles=1),
        rescheduled=dict(cycles=1),
        original_bundles=bundles,
        rescheduled_bundles=bundles,
        cpsat=dict(status="OPTIMAL", bundles=bundles, cycles=1),
        renamed=dict(status="OPTIMAL", bound=1),
    )
    fixed_row = dict(status="OPTIMAL", bundles=bundles, cycles=1, instruction_identity=True, replay_checked=True)
    calls = []
    replays = []

    def isolated(target, *args):
        calls.append(target)
        if target.endswith("prefix_slice:measure_path"):
            return shifted_row
        assert target.endswith("prefix_fixed_reference:measure_path")
        assert json.loads(Path(args[1]).read_text()) == shifted_row
        assert args[2:] == (1, 3, 10.0, 4, 0)
        return fixed_row

    def verify(_tape, original, result, groups, rounds):
        replays.append(result)
        assert (original, groups, rounds) == (bundles, 1, 3)
        return 1

    monkeypatch.setattr(reduced_ladder, "public_tape", lambda _donor: tape)
    monkeypatch.setattr(reduced_ladder, "call_isolated", isolated)
    monkeypatch.setattr(ps, "check", lambda *_: 1)
    monkeypatch.setattr(fixed, "verify", verify)

    expected = shifted_row | {"fixed_cpsat": fixed_row}
    assert reduced_ladder.cached_prefix_slice(880, 1, 3, tmp_path) == expected
    assert reduced_ladder.cached_prefix_slice(880, 1, 3, tmp_path) == expected
    assert calls == [
        "scripts.research.prefix_slice:measure_path",
        "scripts.research.prefix_fixed_reference:measure_path",
    ]
    assert replays == [fixed_row]


def test_native_fixed_control_cache_is_bound_to_the_emitted_tape(tmp_path, monkeypatch):
    import json
    from pathlib import Path

    from scripts import reduced_ladder
    from scripts.research import prefix_fixed_native

    kernel = tmp_path / "native.json"
    tape = dict(forest_height=10, batch_size=8, rounds=3, instrs=[{"load": [["const", 1, 0]]}])
    kernel.write_text(json.dumps(tape))
    calls = []
    replays = []

    def isolated(target, path, dtime, workers, seed):
        assert target == "scripts.research.prefix_fixed_native:measure_path"
        assert (dtime, workers, seed) == (10.0, 4, 0)
        source = json.loads(Path(path).read_text())["instrs"]
        calls.append(source)
        return {
            "source_sha256": reduced_ladder.tape_sha({"instrs": source}),
            "layouts": ["frozen7", "local8"],
            "greedy": {"cycles": 1, "bundles": source},
            "fixed_cpsat": {"status": "OPTIMAL", "cycles": 1, "hit_wall_clock": False, "bundles": source},
        }

    monkeypatch.setattr(reduced_ladder, "call_isolated", isolated)
    monkeypatch.setattr(prefix_fixed_native, "replay", lambda _tape, bundles: replays.append(bundles) or 1)
    first = reduced_ladder.cached_fixed_native(kernel, tmp_path)
    assert reduced_ladder.cached_fixed_native(kernel, tmp_path) == first
    assert len(calls) == 1
    assert replays == [tape["instrs"]] * 2
    assert "bundles" not in first["fixed_cpsat"]
    tape["instrs"] = [{"load": [["const", 1, 1]]}]
    kernel.write_text(json.dumps(tape))
    changed = reduced_ladder.cached_fixed_native(kernel, tmp_path)
    assert len(calls) == 2
    assert changed["fixed_cpsat"]["source_sha256"] != first["fixed_cpsat"]["source_sha256"]


def test_native_fixed_backend_error_keeps_the_verified_path_bound():
    import subprocess
    import sys

    code = """
from unittest.mock import patch
from scripts.research.prefix_fixed_native import measure

tape = {
    'forest_height': 1, 'batch_size': 8, 'rounds': 0,
    'instrs': [
        {'load': [['const', 1, 6]]},
        {'load': [['load', 2, 1]]},
        {'load': [['vload', 16, 2]]},
        {'store': [['vstore', 2, 16]]},
    ],
}
with (
    patch('ortools.sat.python.cp_model.CpSolver.Solve', side_effect=IndexError('absl::btree_map::at')),
    patch('scripts.research.prefix_fixed_native.replay', side_effect=lambda _tape, bundles: len(bundles)),
):
    result = measure(tape)
row = result['fixed_cpsat']
assert result['original']['cycles'] == result['greedy']['cycles'] == row['bound'] == 4
assert row['status'] == 'ERROR' and row['bound_matches_verified_schedule']
assert row['deterministic_time'] is None and 'bundles' not in row
assert [(attempt['status'], attempt['hinted'], attempt['deterministic_time']) for attempt in row['attempts']] == [
    ('ERROR', True, None), ('ERROR', False, None),
]
"""
    subprocess.run([sys.executable, "-c", code], check=True)


def test_retired_capture_registers_protect_future_capture_sources(monkeypatch):
    monkeypatch.setattr(ps.frozen, "SCRATCH_SIZE", 48)
    thinned = [
        {"load": [["const", 24, 1], ["const", 32, 2]]},
        {"load": [["const", 40, 3]]},
    ]
    live_outs = {i: ((10 if i < 8 else 20, "alu", 0), ("s", 32 if i < 8 else 40)) for i in range(16)}
    restore, groups, free = ps.retired_capture_registers(thinned, [4, 5], live_outs, 2, ps.touched_words(thinned))
    assert restore == 8
    assert groups == {0: 24, 1: 32}
    assert set(next(free) for _ in range(3)).isdisjoint({0, 24, 32, 40})
