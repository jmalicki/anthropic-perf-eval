"""Check the archived calendar identity before decoding any changed clocks."""

import json
from pathlib import Path

import pytest

from study import CALENDAR_DIGESTS, read_calendar


def test_calendar_identity(tmp_path):
    source_digest = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
    directory = Path(__file__).resolve().parent.parent / "native-proof-strength"
    calendars = {size: directory / f"joint-flow-calendar-{size}.json" for size in CALENDAR_DIGESTS}
    for size, file in calendars.items():
        assert len(read_calendar(file, size, source_digest)) == size
    with pytest.raises(ValueError, match="177-clock calendar digest mismatch"):
        read_calendar(calendars[542], 177, source_digest)

    modified = json.loads(calendars[542].read_bytes())
    index = next(iter(modified["advanced_active_clocks"]))
    modified["advanced_active_clocks"][index] += 1
    corrupted = tmp_path / "modified.json"
    corrupted.write_text(json.dumps(modified))
    with pytest.raises(ValueError, match="542-clock calendar digest mismatch"):
        read_calendar(corrupted, 542, source_digest)
