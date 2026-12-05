import itertools
from pathlib import Path
from runpy import run_path

from problem import DebugInfo, Machine

STUDY = (
    Path(__file__).resolve().parents[1]
    / "docs/research/native-gather-select-fusion/check.py"
)
GEOMETRY = run_path(str(STUDY))
WIDTH = GEOMETRY["WIDTH"]
conflicting_lanes = GEOMETRY["conflicting_lanes"]


def test_interleaved_children_block_every_other_lane():
    for parity, distance in itertools.product((0, 1), (-1, 1)):
        expected = list(range(1 - parity, WIDTH, 2))
        assert conflicting_lanes(WIDTH, parity, 24, 24 + distance) == expected


def test_disjoint_arms_can_fuse_two_consumers():
    pred, left, right, packed, child, bias = range(0, WIDTH * 6, WIDTH)
    yes, no = 13, 19
    mixed = [{"flow": [("vselect", packed, pred, left, right)]}]
    separate = [
        {"flow": [("vselect", child, pred, left, right)]},
        {"flow": [("vselect", bias, pred, left, right)]},
    ]

    def replay(tape, flags):
        machine = Machine([], tape, DebugInfo(scratch_map={}))
        scratch = machine.cores[0].scratch
        scratch[pred : pred + WIDTH] = flags
        for lane in range(WIDTH):
            scratch[left + lane] = 101 + lane if lane % 2 == 0 else yes
            scratch[right + lane] = 301 + lane if lane % 2 == 0 else no
        machine.run()
        return scratch

    assert conflicting_lanes(WIDTH, 0, left, right) == []
    for flags in itertools.product(range(2), repeat=WIDTH):
        old, new = replay(separate, flags), replay(mixed, flags)
        for lane in range(WIDTH):
            assert new[packed + lane] == old[(child if lane % 2 == 0 else bias) + lane]
            if lane % 2:
                assert new[packed + lane] == (yes if flags[lane] else no)
