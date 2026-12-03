"""Shape guards for layout-dependent retiming."""

import pytest

from scripts.research.terminal_two_hop_packets import retime_fixed


def test_fixed_tape_requires_explicit_shape():
    with pytest.raises(ValueError, match="forest_height"):
        retime_fixed({"instrs": [{"load": [["const", 1, 7]]}]}, 0.1)


def test_fixed_tape_rejects_conflicting_tree_size():
    tape = {
        "instrs": [{"load": [["const", 1, 7]]}],
        "forest_height": 8,
        "batch_size": 256,
        "rounds": 9,
        "n_nodes": 1023,
    }
    with pytest.raises(ValueError, match="n_nodes must agree with forest_height"):
        retime_fixed(tape, 0.1)
