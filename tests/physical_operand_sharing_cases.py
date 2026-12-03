"""Audit joint support, physical lane offsets, and the forced no-search path."""

from types import SimpleNamespace

from scripts.research.physical_operand_sharing import Choice, Operand, share, solve


def test_joint_selection_keeps_one_shared_support_for_two_operands():
    ops = [SimpleNamespace(engine="alu", index=i, slot=["+"]) for i in range(3)]
    ops.append(SimpleNamespace(engine="store", index=3, slot=["store"]))

    def alternatives(a, b):
        choices = (Choice(a, frozenset({a})), Choice(b, frozenset({b})))
        return Operand(1, 0, choices[0], choices)

    operands = [(), (), (), (alternatives(0, 2), alternatives(1, 2))]
    kept, report = solve(ops, operands, deterministic_time=1, wall_backstop=60)
    assert kept == {2, 3}
    assert report["status"] == "OPTIMAL"
    assert report["objective"] == report["bound"] == 2


def test_load_offset_rebinding_uses_the_encoded_base_and_pre_cycle_version():
    tape = {
        "forest_height": 3,
        "batch_size": 8,
        "rounds": 2,
        "instrs": [
            {"load": [["const", 3, 4]]},
            {"load": [["load", 21, 3]]},
            {"flow": [["add_imm", 20, 21, 0]]},
            {"load": [["load_offset", 30, 17, 3]], "flow": [["add_imm", 21, 0, 0]]},
            {"store": [["store", 3, 33]]},
        ],
    }
    result, report = share(tape, deterministic_time=1, wall_backstop=60)
    assert report["status"] == "OPTIMAL"
    assert report["stop"] == "forced"
    assert report["deterministic_time"] == 0
    assert report["removed_counts"] == {"flow": 2}
    assert result["instrs"][1]["load"] == tape["instrs"][1]["load"]
    assert result["instrs"][3]["load"] == [["load_offset", 30, 18, 3]]
    assert result["instrs"][4]["store"] == tape["instrs"][4]["store"]
    assert report["rebound"] == [
        {"index": 3, "arg": 2, "offset": 3, "old_address": 20, "new_address": 21, "writers": [1]}
    ]


def test_vector_rebinding_can_read_the_old_version_of_its_own_destination():
    tape = {
        "forest_height": 3,
        "batch_size": 8,
        "rounds": 2,
        "instrs": [
            {"load": [["const", 1, 15], ["const", 2, 7]]},
            {"valu": [["vbroadcast", 16, 2]]},
            {"valu": [["vbroadcast", 24, 2]], "store": [["vstore", 1, 16]]},
            {"valu": [["+", 16, 24, 24]]},
            {"store": [["vstore", 1, 16]]},
        ],
    }
    result, report = share(tape, deterministic_time=1, wall_backstop=60)
    assert report["removed_counts"] == {"valu": 1}
    assert result["instrs"][2] == {"store": [["vstore", 1, 16]]}
    assert result["instrs"][3] == {"valu": [["+", 16, 16, 16]]}
    assert all(row["writers"] == [2] for row in report["rebound"])
