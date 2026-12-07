"""Check joint displacement against mandatory packet tails and existing lease permissions."""

import pytest

from scripts.emission_record_choices import linked_placements
from solver.count_bounds.linked_packet_placement import apply, linear_tables, translations


def test_two_tables_move_together_without_adding_a_values_lease():
    records = [
        {"depth": 3, "offset": 0, "fields": [1, 2, 0]},
        {"depth": 5, "offset": 24, "fields": [0, 2, 1], "lease_values": True},
    ]
    tables = linear_tables(records, 64)
    assert translations(tables, (3, 5), 64) == [(i, 0) for i in range(4)]
    moved = apply(records, (3, 5), 3, 0, 64)
    assert [r["offset"] for r in moved] == [3, 27]
    assert "lease_values" not in moved[0]
    assert records[0]["offset"] == 0


def test_occupied_neighbor_and_explicit_values_permission():
    records = [
        {"depth": 3, "offset": 0, "fields": [2, 0, 1]},
        {"depth": 5, "offset": 24, "fields": [2, 0, 1]},
        {"depth": 7, "offset": 120, "fields": [2, 0, 1], "lease_values": True},
    ]
    tables = linear_tables(records, 256)
    original = translations(tables, (3, 5), 256)
    leased = translations(tables, (3, 5), 256, allow_values=True)
    assert [move for move in leased if move[1] == 0] == [(0, 0)]
    assert (384, -120) in leased and (384, -120) not in original
    assert (4, 4) not in leased


def test_caller_and_export_must_refer_to_same_records():
    with pytest.raises(ValueError, match="same packet records"):
        linked_placements({"run_options": {"packet_records": []}}, {"packet_records": [{"depth": 3}]})
