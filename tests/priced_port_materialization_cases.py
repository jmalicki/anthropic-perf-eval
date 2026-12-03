from scripts.research.pinned_native_hash_rebinding import Versions
from scripts.research.priced_port_materialization import collect, select, write_window
from scripts.research.retiming_price_certificate import Price


def tape(*bundles):
    return {"forest_height": 6, "batch_size": 8, "rounds": 2, "instrs": list(bundles)}


def test_complete_vector_materializes_over_several_free_physical_slots():
    src = tape(
        {"load": [["const", 1, 30]]},
        {"valu": [["==", 32, 80, 80]]},
        {"alu": []},
        {"alu": []},
        {"alu": []},
        {"store": [["vstore", 1, 32]]},
    )
    out, report = select(src, [Price("arithmetic lanes", 1, 5)], 1)
    assert report["status"] == "OPTIMAL"
    assert report["saved_arithmetic_lanes"] == 8
    assert sum(report["added_issues"].values()) == 8
    assert out["instrs"][-1] == src["instrs"][-1]
    assert [s for b in out["instrs"] for s in b.get("valu", [])] == []


def test_header_dependent_address_has_flow_translation_but_no_literal_load():
    src = tape(
        {"load": [["vload", 1, 30], ["const", 32, 3]]},
        {"alu": [["+", 60, 5, 32]]},
        {"alu": []},
        {"store": [["store", 60, 32]]},
    )
    ops, _, _, options = collect(src)
    i = next(op.index for op in ops if op.slot[0] == "+")
    assert options[i][0]
    assert {offer.engine for offer in options[i][0]} == {"flow"}


def test_earlier_and_later_versions_bound_replacement_writes():
    src = tape(
        {"load": [["const", 1, 32]]},
        {"alu": [["+", 4, 1, 1]]},
        {"alu": [["+", 2, 1, 1]]},
        {"alu": [["-", 1, 2, 1]]},
        {"alu": [["+", 4, 1, 1]]},
        {"load": [["const", 1, 7]]},
    )
    v = Versions(src["instrs"])
    owner = (3, "alu", ("-", 1, 2, 1))
    assert write_window(v, 1, owner, 6) == (3, 3)


def test_rewritten_tape_separates_source_receipt():
    src = tape({"alu": [["+", 5, 0, 0]]}, {"store": [["store", 5, 5]]})
    src["physical_postpass"] = {"result_instruction_sha256": "earlier"}
    out, report = select(src, [Price("arithmetic lanes", 0, 1)], 1)
    assert report["saved_arithmetic_lanes"] == 1
    assert "physical_postpass" not in out
    assert src["physical_postpass"] == {"result_instruction_sha256": "earlier"}


def test_scalar_alu_engine_prices_are_charged_with_either_projection():
    src = tape({"alu": [["+", 5, 0, 0]]}, {"store": [["store", 5, 5]]})
    prices = [Price("alu", 0, 1, 3), Price("load", 0, 2, 1), Price("flow", 0, 2, 1)]
    for projected in (True, False):
        _, report = select(src, prices, 1, project_valu_shift=projected)
        assert report["saved_arithmetic_lanes"] == 1


def test_helper_rejects_change_to_an_unused_load_address():
    import pytest
    from scripts.research.priced_port_materialization import verified_rewrite
    from scripts.research.constant_splat_calendar import operations, source_slots

    src = tape({"load": [["const", 5, 2]]}, {"load": [["load", 22, 5]]})
    changed = [{"load": [["const", 5, 9999]]}, src["instrs"][1]]
    with pytest.raises(ValueError, match="memory read"):
        verified_rewrite(src, changed, operations(source_slots(src)))


def test_shape_requires_complete_consistent_header():
    import pytest
    from scripts.research.priced_port_materialization import checked_layouts

    with pytest.raises(ValueError, match="rounds"):
        checked_layouts({"forest_height": 2, "batch_size": 8})
    with pytest.raises(ValueError, match="n_nodes"):
        checked_layouts(tape() | {"n_nodes": 14})


def test_rematerialization_does_not_activate_an_empty_clock():
    src = tape({}, {"alu": [["+", 5, 0, 0]]}, {"store": [["store", 5, 5]]})
    out, _ = select(src, [Price("arithmetic lanes", 1, 2)], 1)
    assert [bool(b) for b in out["instrs"]] == [False, True, True]
