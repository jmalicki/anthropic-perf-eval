"""scripts/cycle_metric.py: format-2 records carry the simulator count under "cycles"; format-1
records are read with the meaning their producer gave "cycles", never guessed."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scripts.cycle_metric import migrate, scheduled_cycles_of  # noqa: E402


def test_format_two_passes_through():
    row = {"cycles": 902, "scheduled_cycles": 900, "cycle_format": 2}
    assert migrate(row, legacy="scheduled") is row
    assert migrate(row, legacy="simulator") is row


def test_legacy_scheduled_rows():
    """emission_structure.measure / emission_loop / justify sweep rows: "cycles" was the schedule."""
    old = {"name": "x", "cycles": 1012, "simulator_cycles": 1014}
    new = migrate(old, legacy="scheduled")
    assert (new["cycles"], new["simulator_cycles"], new["scheduled_cycles"], new["cycle_format"]) == (
        1014,
        1014,
        1012,
        2,
    )
    # No simulator count recorded: none is invented from the schedule.
    assert migrate({"cycles": 1012}, legacy="scheduled")["cycles"] is None
    assert migrate({"cycles": None, "simulator_cycles": None}, legacy="scheduled")["scheduled_cycles"] is None


@pytest.mark.parametrize("key", ["schedule", "scheduled", "schedule_cycles"])
def test_legacy_simulator_rows(key):
    """Study rows: "cycles" was already the simulator count, the schedule under another key."""
    new = migrate({"cycles": 902, key: 900}, legacy="simulator")
    assert (new["cycles"], new["scheduled_cycles"]) == (902, 900) and key not in new
    assert scheduled_cycles_of({"cycles": 902, key: 900}, legacy="simulator") == 900
    assert migrate({"cycles": 902}, legacy="simulator")["scheduled_cycles"] is None


def test_legacy_simulator_rows_keyed_simulator_cycles():
    # emission_packet_choice / emission_shared_route kept the count only as "simulator_cycles".
    row = migrate({"simulator_cycles": 902, "schedule_cycles": 900}, legacy="simulator")
    assert row["cycles"] == 902
    assert row["simulator_cycles"] == 902
    assert row["scheduled_cycles"] == 900


def test_meaning_is_required():
    with pytest.raises(ValueError):
        migrate({"cycles": 1}, legacy="guess")
    with pytest.raises(ValueError):
        migrate({"cycles": 1, "cycle_format": 3}, legacy="scheduled")
