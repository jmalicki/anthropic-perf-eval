"""Regression checks for physical-clock preservation and paired-header literal selection."""

import pytest

import problem
from upstream.tests import frozen_problem

from scripts.research.constant_issue_repair import checked_ops, recover


def kernel(code):
    return {"forest_height": 10, "batch_size": 256, "rounds": 16, "instrs": code}


def test_joint_literal_engine_change_preserves_inputs_and_gaps():
    source = kernel(
        [
            {"load": [["const", 1, 7], ["const", 2, 3]]},
            {"load": [["const", 3, 1009], ["const", 4, 2039]], "flow": [["add_imm", 6, 1, 7]]},
            {"load": [["const", 5, 4013]]},
            {"alu": [["+", 7, 5, 6]]},
        ]
    )
    result, report = recover(source, [0, 0, 1, 1, 1, 1, 3])
    assert report["scheduled_ticks"] == 4
    assert report["cycles"] == 3
    machines = (
        problem.Machine([0] * 64, result["instrs"], problem.DebugInfo({}), n_cores=1),
        frozen_problem.Machine([0] * 64, result["instrs"], frozen_problem.DebugInfo({}), n_cores=1),
    )
    for machine in machines:
        machine.run()
        assert machine.cycle == report["cycles"]
    assert result["instrs"][2] == {}
    assert sorted((m["from"], m["to"]) for m in report["moves"]) == [("flow", "alu"), ("load", "flow")]
    assert result["instrs"][1]["alu"] == [["+", 6, 1, 1]]


def test_layout_specific_immediate_base_stays_dynamic():
    source = kernel(
        [
            {"load": [["vload", 8, 0]]},
            {"flow": [["add_imm", 32, 12, 17]], "load": [["const", 33, 193], ["const", 34, 521]]},
            {"load": [["const", 35, 65539]]},
        ]
    )
    # Header word four is the forest pointer. Its constant differs across layouts.
    with pytest.raises(ValueError, match="no recovered encoding"):
        recover(source, [0, 1, 1, 1, 1])


def test_seed_cannot_move_a_reader_before_its_producer():
    source = kernel([{"load": [["const", 7, 24]]}, {"alu": [["+", 8, 7, 7]]}])
    with pytest.raises(ValueError, match="source dependencies"):
        recover(source, [0, 0])
    with pytest.raises(ValueError, match="nonnegative integer"):
        recover(source, [True, 1])


def test_excludes_control_flow_and_wrong_source_issue_width():
    with pytest.raises(ValueError, match="straight-line"):
        checked_ops(kernel([{"flow": [["halt"]]}]))
    with pytest.raises(ValueError, match="issue width"):
        checked_ops(kernel([{"load": [["const", i, i] for i in range(3)]}]))


def exchange_tape():
    return kernel(
        [
            {"load": [["const", 1, 9], ["const", 2, 3]]},
            {"load": [["load", 3, 1], ["const", 4, 20]]},
            {"alu": [["+", 5, 3, 2]], "flow": [["add_imm", 6, 0, 13]], "load": [["const", 7, 21]]},
            {"store": [["store", 4, 5], ["store", 7, 6]]},
        ]
    )


def test_at_fixed_tick_joint_exchange_uses_load_to_free_flow():
    from scripts.research.scalar_issue_selection import select

    source = exchange_tape()
    # Neither an isolated ALU-to-FLOW change (FLOW is full) nor an ALU-to-LOAD
    # change (the ALU result is unknown) can reduce ALU demand at this tick.
    result, report = select(source, 0.05, radius=0)
    assert report["verified"]
    assert report["moves"] == {"alu to flow": 1, "flow to load": 1}
    assert report["cycles"] == 4
    assert report["retimed"] == 0
    assert sorted(result["instrs"][2]["load"]) == [["const", 6, 13], ["const", 7, 21]]
    assert result["instrs"][2]["flow"] == [["add_imm", 5, 3, 3]]


def test_selector_preserves_tape_when_budgets_expire():
    from scripts.research.scalar_issue_selection import select

    source = exchange_tape()
    result, report = select(source, 0.05, proof_slots=1)
    assert result is source and report["reason"] == "symbolic slot budget exhausted"
    result, report = select(source, 1e-12, radius=0)
    assert result is source
    assert report["blocks"][0]["status"] == "UNKNOWN"
    assert not report["blocks"][0]["accepted"]


def test_layout_dependent_constant_is_never_frozen():
    from scripts.research.scalar_issue_selection import select

    source = kernel(
        [
            {"load": [["vload", 8, 0]]},
            {"alu": [["+", 32, 12, 12]]},
            {"store": [["store", 12, 32]]},
        ]
    )
    result, report = select(source, 0.05, radius=0)
    assert result is source and not report["blocks"]


def test_unproved_candidate_keeps_original(monkeypatch):
    from scripts.research import scalar_issue_selection

    def reject(*args, **kwargs):
        raise ValueError("test proof mismatch")

    monkeypatch.setattr(scalar_issue_selection, "verify_same_memory", reject)
    source = exchange_tape()
    result, report = scalar_issue_selection.select(source, 0.05, radius=0)
    assert result is source and not report["verified"]
    assert report["reason"] == "candidate proof failed: test proof mismatch"


def test_generator_applies_exchange_inside_standalone_pauses():
    from types import SimpleNamespace

    from generate_ssa_kernel import select_scalar_issues

    settings = SimpleNamespace(
        forest_height=10, batch_size=256, rounds=16, scalar_issue_dtime=0.05, scalar_issue_radius=0
    )
    pause = {"flow": [["pause"]]}
    original = [pause, *exchange_tape()["instrs"], pause]
    result, report = select_scalar_issues(original, settings)
    assert report["kind"] == "scalar issue selection"
    assert result[0] == result[-1] == pause and len(result) == len(original)
    assert result[3]["flow"] == [["add_imm", 5, 3, 3]]


def test_subtraction_from_runtime_value_proves_wrapped_immediate():
    from scripts.research.scalar_issue_selection import select

    source = exchange_tape()
    source["instrs"][2]["alu"][0][0] = "-"
    result, report = select(source, 0.05, radius=0)
    assert report["verified"]
    assert result["instrs"][2]["flow"] == [["add_imm", 5, 3, (1 << 32) - 3]]


def test_dynamic_store_beyond_symbolic_model_keeps_valid_input():
    from types import SimpleNamespace

    from generate_ssa_kernel import select_scalar_issues
    from scripts.research.scalar_issue_selection import select

    source = kernel(
        [
            {"load": [["vload", 8, 0], ["const", 33, 9]]},
            {"load": [["load", 34, 33], ["const", 35, 1]]},
            {"alu": [["&", 36, 34, 35]]},
            {"alu": [["+", 37, 14, 36]]},
            {"store": [["store", 37, 35]]},
        ]
    )
    settings = SimpleNamespace(
        forest_height=10, batch_size=256, rounds=16, scalar_issue_dtime=0.05, scalar_issue_radius=0
    )
    result, report = select(source, 0.05, radius=0)
    assert result is source and report["status"] == "unchanged"
    assert "symbolic stores require a select between fixed addresses" in report["reason"]
    unchanged, receipt = select_scalar_issues(source["instrs"], settings)
    assert unchanged is source["instrs"] and receipt is None


def test_standalone_legacy_tape_does_not_assume_header_shape(monkeypatch, tmp_path, capsys):
    import json
    import sys

    from scripts.research import scalar_issue_selection

    source = {
        "instrs": [
            {"load": [["vload", 8, 0], ["const", 20, 9]]},
            {"load": [["load", 21, 20]]},
            {"alu": [["+", 22, 21, 8]]},
            {"store": [["store", 14, 22]]},
        ]
    }
    source_path = tmp_path / "source.json"
    output_path = tmp_path / "selected.json"
    source_path.write_text(json.dumps(source))
    monkeypatch.setattr(
        sys,
        "argv",
        ["scalar_issue_selection", str(source_path), "--out", str(output_path), "--deterministic-time", ".05"],
    )
    scalar_issue_selection.main()
    report = json.loads(capsys.readouterr().out)
    assert json.loads(output_path.read_text()) == source
    assert report["status"] == "unchanged" and not report["verified"]
    assert "forest_height must be an integer" in report["reason"]


def test_warm_clock_checks_register_versions_and_rebinds_engine_order():
    from scripts.research.constant_issue_repair import instruction_digest, transfer_clock

    meta = {"forest_height": 3, "rounds": 2, "batch_size": 8}
    first = {"load": [["const", 10, 3]], "alu": [["+", 20, 0, 0]]}
    donor = meta | {"instrs": [first, {"alu": [["+", 15, 10, 20]]}]}
    target_instrs = [{"alu": [["+", 30, 0, 0]], "load": [["const", 12, 3]]}, {"alu": [["+", 25, 12, 30]]}]
    target = meta | {"instrs": target_instrs}
    plan = {"times": [0, 1, 2], "source_sha256": instruction_digest(donor["instrs"])}
    times, receipt = transfer_clock(donor, target, plan)
    assert times == [1, 0, 2] and receipt["verified_operand_versions"] == 4
    target_instrs[1]["alu"][0][2] = 13
    with pytest.raises(ValueError):
        transfer_clock(donor, target, plan)


def test_warm_target_layout_still_has_to_fit_the_donor_clock():
    from scripts.research.constant_issue_repair import instruction_digest, transfer_clock

    meta = {"forest_height": 3, "rounds": 2, "batch_size": 8}
    donor = meta | {
        "instrs": [{"load": [["const", 10, 3]]}, {"alu": [["+", 20, 10, 10]]}, {"load": [["const", 12, 4]]}]
    }
    target = meta | {
        "instrs": [{"load": [["const", 10, 3]]}, {"alu": [["+", 20, 10, 10]]}, {"load": [["const", 10, 4]]}]
    }
    plan = {"times": [0, 1, 0], "source_sha256": instruction_digest(donor["instrs"])}
    times, _ = transfer_clock(donor, target, plan)
    with pytest.raises(ValueError, match="dependencies"):
        recover(target, times)


def test_warm_transfer_requires_complete_shapes_and_the_exact_donor_digest():
    from scripts.research.constant_issue_repair import instruction_digest, transfer_clock

    donor = kernel([{"load": [["const", 1, 3]]}])
    plan = {"times": [0], "source_sha256": instruction_digest(donor["instrs"])}
    with pytest.raises(ValueError, match="digest"):
        transfer_clock(donor, donor, plan | {"source_sha256": "different"})
    with pytest.raises(ValueError, match="shapes"):
        transfer_clock(donor, donor | {"rounds": 4}, plan)
    with pytest.raises(ValueError, match="n_nodes"):
        transfer_clock(donor, donor | {"n_nodes": 17}, plan)


def test_changed_issue_clock_preserves_original_physical_receipt_in_report():
    from scripts.research.constant_issue_repair import instruction_digest

    source = kernel([{"load": [["const", 1, 3]]}, {"alu": [["+", 2, 1, 1]]}])
    source["physical_postpass"] = {"result_instruction_sha256": instruction_digest(source["instrs"])}
    out, report = recover(source, [0, 2])
    assert "physical_postpass" not in out
    assert report["parent_physical_postpass"] == source["physical_postpass"]
    assert report["sha256"] != report["parent_physical_postpass"]["result_instruction_sha256"]


def test_shift_provenance_for_an_overlapping_vector_operand():
    source = kernel(
        [
            {"load": [["const", 16, 7]]},
            {"valu": [["vbroadcast", 24, 16]]},
            {"alu": [["+", 40, 16, 16]], "valu": [["vbroadcast", 64 + 8 * k, 16] for k in range(6)]},
            {"valu": [["+", 25, 24, 24]]},
            {"store": [["vstore", 16, 25]]},
        ]
    )
    result, report = recover(source, [0, 1, *([2] * 8), 3])
    (shift,) = report["moves"]
    assert shift["operation"] == 9
    assert shift["source_tick"] == 3
    assert shift["source_slot"] == ["+", 25, 24, 24]
    assert shift["output_slots"] == [{"engine": "alu", "slot_index": k} for k in range(1, 9)]
    assert result["instrs"][2]["alu"][1:] == [["+", 25 + k, 24 + k, 24 + k] for k in range(8)]


def test_retiming_moves_the_source_receipt_to_the_report():
    receipt = {"kind": "earlier-pass", "source_sha256": "earlier-tape"}
    source = kernel([{"load": [["const", 7, 24]]}, {"alu": [["+", 8, 7, 7]]}]) | {"physical_postpass": receipt}
    unchanged, original_report = recover(source, [0, 1])
    assert unchanged == source
    assert "parent_physical_postpass" not in original_report

    changed, report = recover(source, [0, 2])
    assert "physical_postpass" not in changed
    assert report["parent_physical_postpass"] == receipt
    assert source["physical_postpass"] == receipt


def test_shape_dependent_literals_require_explicit_consistent_metadata():
    from scripts.research.constant_issue_repair import verify_reference
    from scripts.research.constant_issue_search import discover

    tape = kernel([{"load": [["load", 8, 0]]}, {"flow": [["add_imm", 9, 8, 1009]]}])
    missing = {k: v for k, v in tape.items() if k != "rounds"}
    for invalid, field in ((missing, "rounds"), (tape | {"n_nodes": 17}, "n_nodes")):
        with pytest.raises(ValueError, match=field):
            discover(invalid)
        with pytest.raises(ValueError, match=field):
            recover(invalid, [0, 1])
        with pytest.raises(ValueError, match=field):
            verify_reference(tape, invalid)
    with pytest.raises(ValueError, match="identical benchmark shapes"):
        verify_reference(tape, tape | {"rounds": 3})


@pytest.mark.parametrize("compact", [False, True])
def test_reallocated_tape_tracks_physical_postpass(tmp_path, monkeypatch, compact):
    import json

    from scripts.research import stored_d9_reallocate
    from scripts.research.constant_issue_repair import instruction_digest, lift_source

    code = [{"load": [["const", 75, 71]]}]
    if compact:
        code.append({"load": [["const", 76, 72]]})
    source = kernel(code)
    parent = {"result_instruction_sha256": instruction_digest(source["instrs"])}
    source["physical_postpass"] = parent
    _, fixed = lift_source(source)
    # This miniature tape exercises provenance without simulating the full benchmark.
    monkeypatch.setattr(stored_d9_reallocate, "check_frame", lambda *args: None)

    output = tmp_path / "reallocated"
    report = stored_d9_reallocate.reallocate(source, fixed, output, pooled=True, memory_source="test")
    candidate = json.loads((output / "kernel.json").read_text())

    changed = instruction_digest(candidate["instrs"]) != parent["result_instruction_sha256"]
    assert changed == compact
    if compact:
        assert "physical_postpass" not in candidate
        assert report["parent_physical_postpass"] == parent
    else:
        assert candidate["physical_postpass"] == parent
        assert "parent_physical_postpass" not in report
    assert json.loads((output / "result.json").read_text()) == report
    assert source["physical_postpass"] == parent
