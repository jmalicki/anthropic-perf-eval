import pytest

from scripts.research.header_vector_materialization import analyze, materialize, verify_rewrite
from scripts.research.constant_issue_repair import checked_ops


def tape():
    return dict(
        forest_height=10,
        batch_size=256,
        rounds=16,
        physical_postpass={"source": "earlier instructions"},
        instrs=[
            {"load": [["vload", 8, 0]], "valu": [["==", 80, 96, 96]]},
            {"alu": [[">>", 40, 8, 80]]},
            {"flow": [["add_imm", 41, 0, 128]]},
            {"load": [["const", 42, 5]]},
            {"store": [["store", 8, 40], ["store", 10, 41]]},
            {"store": [["store", 11, 42]]},
        ],
    )


def test_one_vector_replaces_three_different_scalar_values():
    source = tape()
    result, report = materialize(source, preferred=[("flow", 2, 3), ("load", 3, 4)])
    assert report["status"] == "OPTIMAL"
    assert len(report["added"]) == 1
    assert [(tick, engine) for tick, engine, _ in report["removed"]] == [(1, "alu"), (2, "flow"), (3, "load")]
    assert len({slot[-1] for bundle in result["instrs"] for slot in bundle.get("store", [])}) == 3
    assert report["parent_physical_postpass"] == source["physical_postpass"]
    assert "physical_postpass" not in result
    # The two newly empty execution ticks retain a non-debug issue key.
    assert result["instrs"][2:4] == [{"flow": []}, {"load": []}]


def test_scalar_mode_moves_a_later_alu_into_the_free_slot():
    source = tape()
    source["instrs"][1], source["instrs"][2] = source["instrs"][2], source["instrs"][1]
    result, report = materialize(source, engine="alu", preferred=[("alu", 2, 3)])
    assert len(report["added"]) == 1
    assert len(report["removed"]) == 1
    assert result["instrs"][2] == {"alu": []}
    assert result["instrs"][1]["alu"] == report["added"]


def test_shadow_excludes_prior_value_read_on_first_overwrite():
    source = tape()
    source["instrs"][3]["alu"] = [["+", 1535, 1535, 8]]
    _, _, _, banks = analyze(source)
    assert all(base + 8 <= 1535 for _, base in banks)


def test_requires_header_shape_and_consistent_node_count():
    source = tape()
    with pytest.raises(ValueError, match="n_nodes"):
        materialize(source | {"n_nodes": 7})
    del source["rounds"]
    with pytest.raises(ValueError, match="rounds"):
        materialize(source)


def test_skips_uncounted_insertion_tick():
    source = tape()
    source["instrs"][1] = {}
    result, report = materialize(source, preferred=[("load", 3, 4)])
    assert result == source and report["offers"] == 0


def test_checker_catches_changed_unused_load_address():
    source = tape()
    source["instrs"][5]["load"] = [["load", 90, 8]]
    result, report = materialize(source, preferred=[("flow", 2, 3), ("load", 3, 4)])
    ops = checked_ops(source)
    retired = {op.index for op in ops if (op.cycle, op.engine, op.slot) in report["removed"]}
    result["instrs"][5]["load"][0][2] = 80
    with pytest.raises(ValueError, match="operand differs at tick 5"):
        verify_rewrite(source, ops, checked_ops(result), retired, "valu", len(report["added"]))
