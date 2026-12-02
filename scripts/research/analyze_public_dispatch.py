"""Analyze the first 64-way packed dispatch family in a caller-supplied code image."""

import collections, json, sys

code = json.load(open(sys.argv[1]))["instrs"]
starts = [pc - 1 for pc, b in enumerate(code) if ["jump_indirect", 802] in b.get("flow", [])]
assert len(starts) == 64
assert all(code[p] and code[p + 1] for p in starts)
changed = []
for offset in (0, 1):
    for engine in ("alu", "valu", "load", "store", "flow"):
        lengths = {len(code[p + offset].get(engine, [])) for p in starts}
        assert len(lengths) == 1, (offset, engine, lengths)
        for slot in range(next(iter(lengths))):
            variants = {tuple(code[p + offset][engine][slot]) for p in starts}
            if len(variants) > 1:
                changed.append((offset, engine, slot, variants))
print("static PCs", len(code), "nonempty", sum(bool(x) for x in code), "first family size", len(starts))
print(
    "family range",
    min(starts),
    max(starts),
    "adjacent distances",
    collections.Counter(b - a for a, b in zip(sorted(starts), sorted(starts)[1:])).most_common(4),
)
print("varying slots", [(offset, e, i, len(v)) for offset, e, i, v in changed])
assert [(o, e, i, len(v)) for o, e, i, v in changed] == [
    (0, "alu", 10, 8),
    (0, "alu", 11, 8),
    (0, "store", 0, 8),
    (0, "store", 1, 8),
    (1, "store", 0, 8),
    (1, "store", 1, 8),
]
cols = [[tuple(code[p + off][engine][slot]) for p in starts] for off, engine, slot, _ in changed]
print("pairwise distinct variant pairs")
for a in range(len(cols)):
    print(a, [len(set(zip(cols[a], cols[b]))) for b in range(len(cols))])
assert all(
    len(set(zip(cols[i], cols[j]))) == (8 if ((i in (0, 2, 3)) == (j in (0, 2, 3))) else 64)
    for i in range(6)
    for j in range(6)
)
print("64 variants form Cartesian product of two independent eight-way source signatures")

# One case in each family executes on a path; the second bundle dispatches the
# next lane, except the last family which rejoins the common linear suffix.
for reg in (802, 801, 804, 799, 803, 805, 806, 1, 3, 2, 5, 0, 4, 6, 7, None):
    target = ["jump_indirect", reg] if reg is not None else ["jump", 61848]
    family = [i - 1 for i, b in enumerate(code) if target in b.get("flow", [])]
    assert len(family) == 64
    for off in (0, 1):
        assert all(
            len(code[p + off].get("alu", [])) == 12
            and len(code[p + off].get("valu", [])) == 6
            and len(code[p + off].get("load", [])) == 2
            and len(code[p + off].get("store", [])) == 2
            for p in family
        )
    changes = []
    for off in (0, 1):
        for e in ("alu", "valu", "load", "store", "flow"):
            counts = {len(code[p + off].get(e, [])) for p in family}
            assert len(counts) == 1
            for j in range(next(iter(counts))):
                variants = {tuple(code[p + off][e][j]) for p in family}
                if len(variants) > 1:
                    changes.append((off, e, j, len(variants)))
    assert len(changes) == 6 and all(n == 8 for _, _, _, n in changes)
    print("next", reg, "variants", len(family), "varying", changes)
