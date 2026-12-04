import pytest

from scripts.research.dead_packet_store_lanes import lower


def fixture(values_only=True):
    return {
        "forest_height": 3,
        "batch_size": 8,
        "rounds": 1,
        "values_only": values_only,
        "instrs": [
            {"load": [["const", 1, 5], ["const", 7, 37]]},
            {"load": [["load", 2, 1]], "alu": [["+", 20, 7, 7]]},
            {"store": [["vstore", 2, 16]]},
        ],
    }


def test_removes_only_disposable_index_lane():
    tape = fixture() | {"physical_postpass": {"result_instruction_sha256": "old"}}
    result, report = lower(tape)
    assert report["retired"] == 1
    assert [r["changed"] for r in report["proof"]] == [1, 1]
    assert "alu" not in result["instrs"][1]
    assert "alu" in tape["instrs"][1]
    assert "physical_postpass" not in result


def test_preserves_observable_index_output_and_address_reads():
    tape = fixture(False)
    assert lower(tape)[0] == tape
    tape = fixture()
    tape["instrs"][2]["load"] = [["load", 3, 20]]
    tape["instrs"][0]["load"][1][-1] = 2
    assert lower(tape)[0] == tape


def test_rejects_wrong_shape():
    with pytest.raises(ValueError, match="node count"):
        lower(fixture() | {"n_nodes": 999})


def test_symbolic_guard_rejects_observable_value_even_if_proposed():
    from copy import deepcopy

    from scripts.research.constant_issue_repair import checked_ops
    from scripts.research.dead_packet_store_lanes import verify

    tape = fixture()
    tape["instrs"][0]["load"][0][-1] = 6
    candidate = deepcopy(tape)
    del candidate["instrs"][1]["alu"]
    with pytest.raises(ValueError, match="protected output"):
        verify(tape, checked_ops(tape), checked_ops(candidate))


def test_preserves_original_occupied_ticks():
    tape = fixture()
    update = tape["instrs"][1].pop("alu")
    tape["instrs"].insert(2, {"alu": update})
    assert lower(tape)[0] == tape


@pytest.mark.parametrize("opcode", ["//", "cdiv", "%"])
def test_disposable_store_can_feed_trapping_arithmetic(opcode):
    tape = fixture()
    tape["instrs"][1]["load"].append(["const", 8, 10])
    tape["instrs"][2]["flow"] = [["add_imm", 3, 2, 4]]
    tape["instrs"].extend(
        [
            {"load": [["load", 4, 3], ["load", 5, 8]]},
            {"alu": [[opcode, 6, 5, 4]]},
        ]
    )
    with pytest.raises(ValueError, match="potentially trapping"):
        lower(tape)
