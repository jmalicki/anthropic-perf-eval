"""Whole-kernel native lowering for a certified broadcast reload lease."""

import json

import pytest

from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import simulate_samples
from verification.kernel_dataflow import check


@pytest.mark.deep
def test_two_staged_broadcasts_replay_with_a_restored_values_window(tmp_path):
    path = tmp_path / "broadcast-reload.json"
    shape = {"forest_height": 5, "rounds": 3, "batch_size": 16, "values_only": True}
    tape, stats = build_kernel_with_args(
        **shape,
        use_greedy=False,
        no_cse_groups=True,
        cpsat_deterministic_time=2.0,
        cpsat_workers=1,
        cpsat_time_limit=240,
        broadcast_reload_limit=2,
        force_broadcast_reload=True,
        index_form="mirrored",
        greedy_barriers="none",
        execution_contract="graded",
        memory_contract="frame-preserving",
        output_json=str(path),
        verbose=False,
    )
    graph = json.loads(path.read_text())
    assert dict(stats["transform_sites"])["broadcast-reload"] == 2
    by_id = {op["id"]: op for op in graph["ssa_ops"]}
    writes = {op_id for op_id, op in by_id.items() if op["opcode"] == "store"}
    assert len(writes) == 16
    reloads = [
        op
        for op in by_id.values()
        if op["opcode"] == "vload"
        and len({edge["source"] for edge in op.get("mem_deps", ()) if edge["kind"] == "raw"} & writes) == 8
    ]
    assert len(reloads) == 2
    assert any(
        op["opcode"] == "vstore"
        and {reload["id"] for reload in reloads}
        <= {edge["source"] for edge in op.get("mem_deps", ()) if edge["kind"] == "war"}
        for op in by_id.values()
    )
    proof = check(tape, graph)
    assert proof.ok, proof.findings[:1]
    assert simulate_samples(shape | {"instrs": tape})["cycles"] == len(tape)


RELOAD_GUARD_OPTIONS = {
    "forest_height": 5,
    "rounds": 3,
    "batch_size": 16,
    "values_only": True,
    "no_cse_groups": True,
    "cpsat_deterministic_time": 2.0,
    "cpsat_workers": 1,
    "cpsat_random_seed": 0,
    "index_form": "mirrored",
    "greedy_barriers": "none",
    "execution_contract": "graded",
    "memory_contract": "frame-preserving",
    "verbose": False,
}
# A trivial valid bound suffices to exercise the native binding's guard
# without routing a falsified certificate through the CLI's proof reader.
TRIVIAL_FLOOR = {"value": 1}


def test_native_rejects_full_graph_bounds_and_certified_restrictions_on_reload():
    """The binding refuses a certified bound or certified restrictions together with broadcast
    reload before it solves anything."""
    options = RELOAD_GUARD_OPTIONS
    with pytest.raises(RuntimeError, match="certified makespan lower bound.*structural alternatives"):
        build_kernel_with_args(**options, broadcast_reload_limit=2, cpsat_makespan_lower_bound=TRIVIAL_FLOOR)

    # Both current and archived count-bounds payloads carry provenance.
    for provenance in (
        {"certified": True},
        {"scope": "FULL PROGRAM; instance sha256 " + "a" * 64 + "; U=50 (incumbent)"},
    ):
        restriction = {"fix_not": {"0": ["load"]}, **provenance}
        with pytest.raises(RuntimeError, match="certified choice restrictions.*structural alternatives"):
            build_kernel_with_args(**options, broadcast_reload_limit=2, choice_restrictions=restriction)


@pytest.mark.deep  # three CP-SAT builds (with the refusals above: 36 s in CI)
def test_reload_guards_accept_a_bound_without_reload_and_manual_restrictions_with_it():
    options = RELOAD_GUARD_OPTIONS
    original, _ = build_kernel_with_args(**options)
    checked, _ = build_kernel_with_args(**options, cpsat_makespan_lower_bound=TRIVIAL_FLOOR)
    assert len(checked) == len(original)
    manual = {
        "fix_not": {"0": ["load"]},
        "scope": "manual forcing of a complete encoding vector (oracle, not certified)",
    }
    tape, stats = build_kernel_with_args(**options, broadcast_reload_limit=2, choice_restrictions=manual)
    assert dict(stats["transform_sites"])["broadcast-reload-offers"] == 2
    assert simulate_samples(options | {"instrs": tape})["cycles"] == len(tape)


def test_native_rejects_reload_controls_before_parsing_a_cut():
    import scheduler_rs

    with pytest.raises(ValueError, match="broadcast reload requires whole-kernel CP-SAT"):
        scheduler_rs.build_tick_tock_kernel_ssa(
            5, 63, 16, 3, use_cpsat=True, subprogram_json="{}", broadcast_reload_limit=1, force_broadcast_reload=True
        )


@pytest.mark.deep  # a CP-SAT build per policy (under 17 s each in CI)
@pytest.mark.parametrize("policy", ["auto_xor_masks", "auto_cached_pair_high"])
def test_greedy_screen_turns_off_reload_without_losing_final_choice(policy):
    kwargs = {
        "forest_height": 4,
        "batch_size": 8,
        "rounds": 3,
        "execution_contract": "graded",
        "memory_contract": "frame-preserving",
        "values_only": True,
        "cpsat_deterministic_time": 1.0,
        "cpsat_workers": 1,
        "verbose": False,
        "broadcast_reload_limit": 2,
        policy: True,
    }
    _, stats = build_kernel_with_args(**kwargs)
    assert "broadcast-reload-offers" in dict(stats["transform_sites"])


def test_saved_plan_reload_flags_do_not_reach_greedy_address_prebuild(tmp_path, monkeypatch):
    from scripts.research import native_broadcast_reload

    path = tmp_path / "plan.json"
    path.write_text(
        json.dumps(
            {
                "forest_height": 5,
                "groups": 2,
                "rounds": 3,
                "build_options": {"broadcast_reload_limit": 2, "force_broadcast_reload": True},
                "incumbent": {"address_encoding": []},
            }
        )
    )

    def build(*, output_json, **kwargs):
        assert kwargs["use_greedy"]
        assert kwargs["broadcast_reload_limit"] == 0 and not kwargs["force_broadcast_reload"]
        from pathlib import Path

        Path(output_json).write_text("{}")

    monkeypatch.setattr(native_broadcast_reload, "build_kernel_with_args", build)
    monkeypatch.setattr(native_broadcast_reload, "match_sites", lambda _: [])
    monkeypatch.setattr(native_broadcast_reload, "materialise", lambda *_: {})
    options = native_broadcast_reload.plan_options(path, tmp_path)
    assert options["broadcast_reload_limit"] == 2 and options["force_broadcast_reload"]


def test_public_restrictions_file_preserves_manual_boundary(tmp_path, capsys):
    import argparse

    from kernel_build_args import add_kernel_build_args
    from solver.count_bounds.producers import force_vector, to_scheduler

    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    path = tmp_path / "choice.json"
    kinds = {"7": "select_choice"}
    manual = force_vector(kinds, {"7": "vselect"})
    path.write_text(json.dumps(manual))
    parsed = parser.parse_args(["--choice-restrictions", str(path)]).choice_restrictions
    assert parsed["fix_not"] == manual["fix_not"]
    assert parsed["scope"] == "manual forcing (not certified)"

    certified = to_scheduler(
        {
            "program": {"kinds": kinds},
            "scope": "FULL PROGRAM",
            "instance_sha256": "a" * 64,
            "U": 50,
            "U_source": "validated incumbent",
            "restrictions": {"fix_not": manual["fix_not"]},
        }
    )
    legacy = {key: value for key, value in certified.items() if key != "certified"}
    for payload in (certified, legacy):
        path.write_text(json.dumps(payload))
        with pytest.raises(SystemExit):
            parser.parse_args(["--choice-restrictions", str(path)])
        assert "use --count-bounds to derive a fresh certificate" in capsys.readouterr().err
