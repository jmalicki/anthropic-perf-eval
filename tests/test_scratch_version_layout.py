from copy import deepcopy

import pytest

from scripts.research.scratch_version_layout import ScratchLayout, allocate, verify_versions


def test_recolor_keeps_full_vector_and_precommit_store_versions():
    logical = [
        {"load": [["const", 1, 16], ["const", 2, 0]]},
        {"load": [["vload", 16, 2]], "alu": [["+", 3, 1, 1]]},
        {"alu": [["+", 16, 16, 3]], "store": [["vstore", 1, 16]]},
        {"load": [["load", 0, 1]]},
    ]
    layout = ScratchLayout(logical, 24)
    tape = layout.lower(allocate(layout, 12))
    assert verify_versions(logical, tape, 24, 12) == 15
    assert tape[2]["store"][0][2] == tape[1]["load"][0][1]
    mutation = deepcopy(tape)
    mutation[2]["alu"][0][3] = mutation[0]["load"][0][1]
    with pytest.raises(ValueError, match="reaching word definition"):
        verify_versions(logical, mutation, 24, 12)


def test_recoloring_rejects_unmodeled_indirect_control_read():
    tape = [{"load": [["const", 3, 2]]}, {"flow": [["jump_indirect", 3]]}]
    with pytest.raises(ValueError, match="unsupported flow"):
        ScratchLayout(tape, 8)
    with pytest.raises(ValueError, match="unsupported flow"):
        verify_versions(tape, tape, 8, 8)
