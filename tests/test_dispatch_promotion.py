"""Independent regressions for branch-joined private-word promotion."""

from copy import deepcopy
from itertools import product

import pytest

from solver.control_dispatch.promotion import promote_private_words

CAPS = {"alu": 12, "load": 2, "store": 2}


def access(engine, slot):
    name = slot[0]
    if engine == "alu" and name == "+":
        return [slot[2], slot[3]], [slot[1]]
    if engine == "load" and name in ("load", "vload"):
        return [slot[2]], list(range(slot[1], slot[1] + (8 if name == "vload" else 1)))
    if engine == "store" and name in ("store", "vstore"):
        return [slot[1], *range(slot[2], slot[2] + (8 if name == "vstore" else 1))], []
    raise ValueError("unsupported fixture instruction")


def apply(code, *, private=frozenset(range(100, 108)), bindings=None, constants=None, zero=0):
    return promote_private_words(
        code,
        [[0, 1], [2, 3]],
        private=private,
        bindings=bindings or {100: 40, 103: 41},
        constants=constants or {0: 0, 10: 100, 11: 103},
        zero=zero,
        scratch_access=access,
        capacities=CAPS,
    )


def fixture():
    return [
        {"load": [("load", 30, 10)], "store": [("vstore", 10, 20)]},
        {"store": [("vstore", 10, 20), ("store", 11, 7)]},
        # Copying lane 0 must read the old value of scratch 20, not this write.
        # The scalar STORE is the last writer of the overlapping lane 3.
        {"alu": [("+", 20, 1, 2)], "store": [("vstore", 10, 20), ("store", 11, 7)]},
        {},
    ]


def run(code, path, scratch, memory):
    scratch, memory = list(scratch), list(memory)
    for pc in path:
        old_s, old_m = list(scratch), list(memory)
        for engine, slots in code[pc].items():
            for slot in slots:
                name = slot[0]
                if engine == "alu":
                    scratch[slot[1]] = (old_s[slot[2]] + old_s[slot[3]]) & 0xFFFFFFFF
                elif engine == "load":
                    for lane in range(8 if name == "vload" else 1):
                        scratch[slot[1] + lane] = old_m[old_s[slot[2]] + lane]
                elif engine == "store":
                    for lane in range(8 if name == "vstore" else 1):
                        memory[old_s[slot[1]] + lane] = old_s[slot[2] + lane]
    return scratch, memory


def test_all_branches_keep_old_scratch_and_last_overlapping_store():
    original = fixture()
    retained = deepcopy(original)
    promoted = apply(original)
    assert original == retained
    assert all(not b.get("store") for b in promoted)
    for first, second in product((0, 1), (2, 3)):
        scratch = list(range(80))
        scratch[0], scratch[10], scratch[11] = 0, 100, 103
        scratch[1], scratch[2], scratch[7] = 91, 73, 777
        memory = list(range(140))
        before_s, before_m = run(original, (first, second), scratch, memory)
        after_s, after_m = run(promoted, (first, second), scratch, memory)
        assert [after_s[40], after_s[41]] == [before_m[100], before_m[103]]
        assert after_m == memory
        assert after_s[30] == before_s[30]
        if second == 2:
            assert after_s[40] == scratch[20]
            assert after_s[41] == scratch[7]


def test_rejects_alias_unknown_read_and_missing_definition():
    with pytest.raises(ValueError, match="distinct scratch"):
        apply(fixture(), bindings={100: 40, 103: 40})
    unknown = fixture()
    unknown[2].setdefault("load", []).append(("load", 31, 12))
    with pytest.raises(ValueError, match="later read may observe"):
        apply(unknown)
    overlapping = fixture()
    overlapping[2].setdefault("load", []).append(("load", 31, 10))
    with pytest.raises(ValueError, match="later read observes"):
        apply(overlapping)
    missing = fixture()
    missing[1] = {}
    with pytest.raises(ValueError, match="entry value"):
        apply(missing)


def test_rejects_partial_private_store_and_unfresh_outputs():
    with pytest.raises(ValueError, match="crosses the private"):
        apply(fixture(), private=frozenset({100, 103}))
    used = fixture()
    used[0].setdefault("alu", []).append(("+", 42, 40, 0))
    with pytest.raises(ValueError, match="already used"):
        apply(used)
    changed_zero = fixture()
    changed_zero[0].setdefault("alu", []).append(("+", 0, 1, 2))
    with pytest.raises(ValueError, match="copy source is modified"):
        apply(changed_zero)
