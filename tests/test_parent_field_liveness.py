from scripts.research.parent_field_liveness import Calendar, select


def test_rehome_handles_same_bundle_old_value_and_rejects_later_clobber():
    code = [
        {"load": [["const", 0, 5], ["const", 1, 7]]},
        {"alu": [["^", 2, 0, 1], ["+", 3, 1, 0]]},
        {"store": [["store", 3, 2]]},
    ]
    calendar = Calendar(code)
    (token,) = calendar.effects[1, "alu", ("^", 2, 0, 1)][0]
    edits, failure = calendar.rehome({token: 0})
    assert failure is None
    assert edits[2, "store", 0] == ["store", 3, 0]
    edits, failure = calendar.rehome({token: 3})
    assert edits is None
    assert "overwritten" in failure


def test_optional_form_selection_preserves_baseline_tie():
    choices = [("packed", 4, {}, 25, 0), ("state", 3, {}, 8, 8)]
    assert select(choices, "time")[0] == "baseline"
    assert select(choices, "footprint")[0] == "packed"
    assert select(choices, "state-alias")[0] == "state"
