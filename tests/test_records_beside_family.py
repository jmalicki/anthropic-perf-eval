"""Packet records beside the packet family (#281): per-group table choice and the checks of
`check_records_beside_family` (explicit users, one table per group and depth, no family
carry for record users, disjoint word ranges including the last stored word)."""

import pytest

from kernel_build_args import args_to_build_kwargs
from scheduler_rs import build_tick_tock_kernel_ssa
from tests.test_packet_records import _options, _replay

DEPTH, BATCH = 3, 136
GROUPS = BATCH // 8


def _family(**extra):
    # The shallow family table (depth 3, two levels) serves groups 0..7.
    return _options(DEPTH, BATCH) | {"shallow_packet_groups": [8], "packet_layout": "child-first"} | extra


def _record(**extra):
    return {"depth": 3, "offset": 64, "fields": [2, 0, 1], "users": list(range(8, GROUPS))} | extra


def _build(options):
    return build_tick_tock_kernel_ssa(**(args_to_build_kwargs(**options) | {"verbose": False}))


def test_records_serve_the_other_groups_and_replay():
    options = _family(packet_records=[_record()])
    instructions, stats = _build(options)
    assert not stats["budget_exceeded"]
    _replay(instructions, options)


def test_record_beside_family_needs_explicit_users():
    record = _record()
    record.pop("users")
    with pytest.raises(ValueError, match="needs explicit users"):
        _build(_family(packet_records=[record]))


def test_group_cannot_read_record_and_family_table_at_one_depth():
    with pytest.raises(ValueError, match="reads both a packet record and a family table"):
        _build(_family(packet_records=[_record(users=[0, 8])]))


def test_record_words_must_avoid_family_words():
    with pytest.raises(ValueError, match="overlap a family table"):
        _build(_family(packet_records=[_record(offset=0)]))


# Instruction sha256 of family-only and plain builds, equal to main at 14517535 (#291):
# records beside the family must leave default emission unchanged.
IDENTITY = {
    "family": "12f277f2829e55a3b58363a050d903c28bec4902de16187226a374f686e3c428",
    "plain": "e4a066acefd4a20731115f641849993ab96ad01658ff6a3b92c6cab1e1f7a6bc",
}


@pytest.mark.parametrize("name", sorted(IDENTITY))
def test_default_emission_identity(name):
    import hashlib
    import json

    extra = {"shallow_packet_groups": [8]} if name == "family" else {}
    instructions, _ = _build(_options(DEPTH, BATCH) | extra)
    digest = hashlib.sha256(json.dumps(instructions, separators=(",", ":")).encode()).hexdigest()
    assert digest == IDENTITY[name]
