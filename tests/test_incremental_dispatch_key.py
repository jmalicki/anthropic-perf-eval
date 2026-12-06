"""Source-independent key and placement guards; no solver is invoked."""

from collections import defaultdict
from itertools import product
from pathlib import Path
from runpy import run_path
import subprocess
import sys
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
STUDY = ROOT / "docs/research/ssa-gather-fields"
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(STUDY))
    MODULE = run_path(str(STUDY / "incremental_key.py"))


def operand(i):
    return {"VReg": {"id": i, "width": "vector"}}


def op(i, dest, opcode, srcs):
    return {"id": i, "dest": f"v{dest}_v", "engine": "valu", "opcode": opcode, "srcs": srcs}


def check_distributed_pair_address_all_boolean_cases_and_wrap():
    pair_key = MODULE["pair_key"]
    for base in (0, 123, (1 << 32) - 1, (1 << 32) - 17):
        for bits in product((0, 1), repeat=6):
            original, distributed = pair_key(base, *bits)
            assert original == distributed
            assert 0 <= distributed < 1 << 32
    with pytest.raises(ValueError, match="Boolean"):
        pair_key(0, 0, 0, 0, 0, 0, 2)
    with pytest.raises(ValueError, match="unsigned"):
        pair_key(-1, 0, 0, 0, 0, 0, 0)


def check_semantic_prefix_finds_fma_and_vselect_forms():
    ops: list[dict[str, Any]] = [
        op(1, 10, "&", [operand(99), operand(98)]),
        op(2, 11, "&", [operand(97), operand(98)]),
        op(3, 12, "==", [operand(90), operand(90)]),
        op(4, 13, "+", [operand(12), operand(12)]),
        op(5, 14, "+", [operand(13), operand(12)]),
        op(6, 15, "multiply_add", [operand(10), operand(13), operand(11)]),
        {
            "id": 7,
            "dest": "v16_v",
            "engine": "flow",
            "opcode": "vselect",
            "srcs": [operand(11), operand(14), operand(13)],
        },
        {
            "id": 8,
            "dest": "v17_v",
            "engine": "flow",
            "opcode": "vselect",
            "srcs": [operand(10), operand(16), operand(11)],
        },
    ]
    assert MODULE["equivalent_prefixes"](ops, 1, 2) == [6, 8]
    ops[-1]["srcs"][2] = operand(12)
    assert MODULE["equivalent_prefixes"](ops, 1, 2) == [6]
    ops[-3]["engine"] = "flow"
    assert MODULE["equivalent_prefixes"](ops, 1, 2) == []


class FakePhysical:
    def __init__(self, *, full_valu=False, constant_end=8):
        self.ssa = {
            1: op(1, 10, "&", [operand(99), operand(98)]),
            2: op(2, 11, "&", [operand(97), operand(98)]),
            3: op(3, 12, "&", [operand(96), operand(98)]),
            4: op(4, 20, "==", [operand(90), operand(90)]),
            5: op(5, 21, "+", [operand(20), operand(20)]),
        }
        self.defs = {int(o["dest"][1:-2]): o for o in self.ssa.values()}
        self.refs = {
            5: (0, "valu", 0),
            200: (0, "store", 0),
            201: (1, "load", 0),
            202: (8, "flow", 0),
            203: (8, "alu", 0),
        }
        self.effects = {self.refs[5]: (set(range(40, 48)), set())}
        self.users = defaultdict(set)
        self.tape = [{"valu": [()] * (6 if full_valu else 0)} for _ in range(10)]
        self.constant_end = constant_end
        self.versions = [(100, ((1, "valu", 0),) * 8), (200, ((2, "valu", 0),) * 8), (300, ((4, "valu", 0),) * 8)]

    def vector(self, op_id):
        assert op_id == 5
        return 40

    def address_cover(self, _op, _keys):
        return set()

    def key_versions(self, _keys, _cover):
        return self.versions

    def blocked(self, _removed):
        return [0] * 1536

    def reaches(self, word, tick):
        for base, (writer, end) in {
            40: ((0, "valu", 0), self.constant_end),
            100: ((1, "valu", 0), 3),
            200: ((2, "valu", 0), 7),
            300: ((4, "valu", 0), 7),
        }.items():
            if base <= word < base + 8:
                return writer if writer[0] < tick <= end else None
        return None


def candidate():
    return {
        "key_defs": [1, 2, 3],
        "address_def": 204,
        "annotation": {"round": 1, "group": 0},
        "all_table_word_writers": [[200]],
        "source_vloads": [201],
        "consumer_ports": [{"root_xor": 203, "child_select": 202}],
    }


def check_temporal_scratch_and_issue_guards_are_independent():
    inspect = MODULE["inspect"]
    positive = inspect(FakePhysical(), [candidate()])
    assert positive["counts"]["original_keys_not_colive"] == 1
    assert positive["counts"]["rolling_key_witness"] == 1
    full = inspect(FakePhysical(full_valu=True), [candidate()])
    assert full["counts"]["scratch_possible_ignoring_slots"] == 1
    assert full["counts"]["rolling_key_witness"] == 0
    assert full["counts"]["first_bit_pair_has_free_valu_slot"] == 0
    assert full["counts"]["last_bit_has_free_valu_slot"] == 0
    clobbered = inspect(FakePhysical(constant_end=4), [candidate()])
    assert clobbered["counts"]["temporal_prerequisite"] == 1
    assert clobbered["counts"]["two_constant_survives"] == 0

    class OnlyInputScratch(FakePhysical):
        def blocked(self, _removed):
            busy = [(1 << 128) - 1] * 1536
            busy[100:108] = [0] * 8
            return busy

    input_only = inspect(OnlyInputScratch(), [candidate()])
    assert input_only["counts"]["two_constant_survives"] == 1
    assert input_only["counts"]["scratch_possible_ignoring_slots"] == 0


def test_isolated_key_and_placement_checks():
    result = subprocess.run([sys.executable, __file__], check=False, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    check_distributed_pair_address_all_boolean_cases_and_wrap()
    check_semantic_prefix_finds_fma_and_vselect_forms()
    check_temporal_scratch_and_issue_guards_are_independent()
