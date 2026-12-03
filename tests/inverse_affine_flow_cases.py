from copy import deepcopy

import pytest

from scripts.research.constant_splat_calendar import operations, source_slots
from scripts.research.inverse_affine_flow import catalog, discover


def example():
    return {
        "forest_height": 4,
        "batch_size": 8,
        "rounds": 3,
        "instrs": [
            {"load": [["const", 1, 3], ["const", 2, 9]], "valu": [["==", 64, 100, 100]]},
            {"valu": [["vbroadcast", 32, 1], ["vbroadcast", 40, 2]], "load": [["const", 3, 6], ["vload", 80, 0]]},
            {"valu": [["vbroadcast", 48, 3]]},
            {"valu": [["&", 72, 80, 64]]},
            {"valu": [["multiply_add", 88, 72, 48, 32]]},
            {"store": [["vstore", 0, 88]]},
        ],
    }


def test_inverse_uses_both_live_arms_and_retires_the_dead_factor():
    tape = example()
    original = deepcopy(tape)
    out, report = discover(tape)
    assert report["removed_arithmetic_lanes"] == 16
    assert any(["vselect", 88, 72, 40, 32] in bundle.get("flow", ()) for bundle in out["instrs"])
    assert all(["vbroadcast", 48, 3] not in bundle.get("valu", ()) for bundle in out["instrs"])
    assert tape == original


def test_missing_true_arm_keeps_existing_program():
    tape = example()
    tape["instrs"][1]["valu"].pop()
    out, report = discover(tape)
    assert out == tape and report["attempts"] == 0


def test_predicate_must_be_boolean_in_every_lane():
    tape = example()
    tape["instrs"][3]["valu"][0][0] = "+"
    ops = operations(source_slots(tape))
    original = next(op for op in ops if op.slot[0] == "multiply_add")
    assert original.index not in catalog(tape, ops)


def test_layout_metadata_required_even_if_no_offers():
    with pytest.raises(ValueError, match="rounds"):
        discover({"forest_height": 4, "batch_size": 8, "instrs": []})


def test_repair_preserves_the_executed_tick_mask():
    tape = example()
    tape["instrs"].insert(4, {})
    out, _ = discover(tape)
    assert [bool(bundle) for bundle in out["instrs"]] == [bool(bundle) for bundle in tape["instrs"]]
