from copy import deepcopy

import pytest

from scripts.research.retiming_memory_flow import (
    ChildParentTable,
    alternate_positive_path,
    load_lanes_read,
    prove_packet_table,
)
from verification.memory_alias import MemLayout, SymbolicKernel


def test_child_parent_table_checks_record_alignment():
    table = ChildParentTable(120, 127, 128, 0xB55A4F09)
    assert table.source_words(120) == (255, 256, 127)
    assert table.source_words(501) == (509, 510, 254)
    for offset in (119, 121, 504):
        with pytest.raises(ValueError, match="aligned"):
            table.source_words(offset)


def _staged_row(layout, xor):
    child_pointer, parent_pointer = layout.forest_p + 5, layout.forest_p + 2
    destination = layout.idx_p
    return [
        {"load": [["const", 0, child_pointer], ["const", 1, parent_pointer]]},
        {"load": [["vload", 8, 0], ["load", 16, 1]]},
        {"load": [["const", 2, destination], ["const", 3, xor]]},
        {
            "alu": [["^", 24, 8, 3], ["^", 25, 9, 3], ["^", 26, 16, 3]],
            "load": [["const", 4, destination + 1], ["const", 5, destination + 2]],
        },
        {"store": [["store", 2, 24], ["store", 4, 25]]},
        {"store": [["store", 5, 26]]},
        {"load": [["vload", 56, 2]], "alu": [["+", 70, 63, 32]]},
        {"alu": [["+", 72, 56, 32], ["+", 73, 57, 32], ["+", 74, 58, 32]]},
    ]


def test_packet_mapping_proof_checks_values_and_bundle_read_versions():
    layout = MemLayout(forest_height=4, batch_size=16, rounds=1)
    table = ChildParentTable(0, 2, 1, 0xB55A4F09)
    tape = _staged_row(layout, table.xor)
    sym = SymbolicKernel(tape, layout).run()
    target = sym.ops[-5].index
    assert sym.ops[target].slot == ["vload", 56, 2]
    live = load_lanes_read(sym.ops)
    assert live[target] == {0, 1, 2}
    assert prove_packet_table(sym, {target}, live, table)["loads_covered_by_three_words"] == 1

    wrong = deepcopy(tape)
    wrong[4]["store"][1][2] = 24
    sym = SymbolicKernel(wrong, layout).run()
    with pytest.raises(ValueError, match="immutable packet equivalence is unproved"):
        prove_packet_table(sym, {target}, load_lanes_read(sym.ops), table)


def test_alternate_path_requires_a_positive_lag():
    shortcuts = {0: [(1, 0), (2, 1)], 1: [(0, 0), (2, 0)]}
    assert not alternate_positive_path(shortcuts, 0, 2)
    shortcuts[1][-1] = (2, 1)
    assert alternate_positive_path(shortcuts, 0, 2)
