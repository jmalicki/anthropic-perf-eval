from dataclasses import replace

import pytest

from scripts.research.modulo_packet_layout import Deep, Geometry, Placement, discover, records, verify


def test_rediscovered_layout_covers_every_node_field_under_both_headers():
    shape = Geometry()
    placements = discover(shape)
    assert placements[0] == Placement(Deep(3, 2050, 0, 5), pitch=60, step=12, center=2086)
    assert {(p.pitch, p.deep.modulus) for p in placements} == {(60, 3), (60, 6)}
    assert {p.center for p in placements} == {2086, 2098, 2110}

    report = verify(shape, placements[0])
    assert report["common_span"] == [2055, 2566]
    assert report["payload_words"] == 504
    setup = report["absolute_pointer_setup"]
    assert setup["base_minus_index_pointer"] == [-4, -5]
    assert setup["root_port_changes_with_one_word_shift"] == 85
    assert (setup["scalar_literals"], setup["vector_broadcasts"]) == (3, 3)
    assert [report["minimum_load_start"], report["maximum_load_stop"]] == [2050, 2566]
    for replay in report["replays"]:
        assert (replay["stores"], replay["vloads"], replay["root_remainders"]) == (504, 168, 128)
    assert [replay["header_words"] for replay in report["replays"]] == [7, 8]


def test_older_pitch_and_colliding_deep_ports_are_refused():
    shape = Geometry()
    witness = discover(shape, maximum_modulus=3)[0]
    with pytest.raises(ValueError, match="payload"):
        verify(shape, replace(witness, pitch=64))
    broken_deep = replace(witness.deep, root_zero=6)
    with pytest.raises(ValueError, match="distinct VLOAD lanes"):
        verify(shape, replace(witness, deep=broken_deep))
    deep = [row for row in records(shape, witness) if row.depth == shape.deep_depth]
    assert {row.ports[0] for row in deep} == {0, 5}
