import pytest

import problem
from scripts.research.two_hop_packet_layout import Hop, Tile, verify_machine
from upstream.tests import frozen_problem


@pytest.fixture
def tile():
    return Tile(30, (Hop((9, 24), True), Hop((-3, 3), False)))


@pytest.mark.parametrize("machine", [frozen_problem, problem])
def test_three_level_packet_readout(tile, machine):
    for pitch, tail in ((63, False), (64, True)):
        report = verify_machine(tile, machine, pitch=pitch, root_first=tail)
        assert report["checked_vloads"] == 3 * 128
        assert report["payload_words"] == 504


def test_forward_window_would_overrun_last_tile(tile):
    with pytest.raises(ValueError, match="VLOAD"):
        verify_machine(tile, frozen_problem, pitch=64)


def test_overlapping_subtrees_refused():
    bad = Tile(30, (Hop((9, 9), True), Hop((-3, 3), False)))
    with pytest.raises(ValueError, match="colliding"):
        verify_machine(bad, frozen_problem)
