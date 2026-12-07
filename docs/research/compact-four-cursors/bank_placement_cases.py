from bank_placement import Epoch, conflicts, solve


def test_last_read_precedes_new_write_in_same_bundle():
    old = [Epoch(1, 3, 0, 4)]
    new = [Epoch(5, 7, 4, 6)]
    assert not conflicts(old, new)
    assert solve({"a": old, "b": new})["banks"] == [["a", "b"]]


def test_separate_epochs_and_source_order():
    paired = [Epoch(1, 2, 0, 1), Epoch(8, 9, 10, 12)]
    in_hole = [Epoch(4, 6, 2, 9)]
    reverse_order = [Epoch(10, 11, 2, 9)]
    assert solve({"paired": paired, "in_hole": in_hole})["bound"] == 1
    result = solve({"paired": paired, "reverse": reverse_order})
    assert result["status"] == "OPTIMAL"
    assert result["banks"] == [["paired"], ["reverse"]]
    assert result["bound"] == 2
