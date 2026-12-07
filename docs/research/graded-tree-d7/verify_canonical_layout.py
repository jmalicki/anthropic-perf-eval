"""Verify all demanded address and value instances of the physical coordinate arm."""

from collections import Counter, defaultdict
from itertools import product
import json
from pathlib import Path

import argparse

import build
from verify_layout import abstract
from verification.scratch_lane_demand import load_demand

p = argparse.ArgumentParser(description=__doc__)
p.add_argument("audit", type=Path)
p.add_argument("tape", type=Path)
p.add_argument("--signed-parent", action="store_true")
p.add_argument("--tagged-parent", action="store_true")
args = p.parse_args()
from signed_parent import selected, tagged_layouts, tagged_child

parent_rows = [selected().row(r) for r in range(8)] if args.signed_parent else [13 + 32 * r for r in range(8)]
if args.tagged_parent:
    parent_rows = [next(tagged_layouts()).row(r) for r in range(8)]
before, links = json.loads(args.audit.read_text())
after = json.loads(args.tape.read_text())
masks = load_demand(before)
rank = {255: 6, 260: 2, 265: 4, 270: 0, 275: 7, 280: 3, 295: 5, 300: 1}
ptr5 = {}
for old, r in rank.items():
    for b3, b4 in product((0, 1), repeat=2):
        n4 = b4 - 2
        ptr5[old + (120, -50)[b3] * n4] = (
            tagged_child(r, b3, b4) if args.tagged_parent else 8 + 32 * r - 8 * n4 - 16 * b3
        )
assert len(ptr5) == 32
before_at = defaultdict(list)
after_at = defaultdict(list)
for prior, now, kind in links:
    t, eng, i = prior
    old = before[t][eng][i]
    t2, eng2, j = now
    new = after[t2][eng2][j]
    assert eng == eng2 == "load"
    mask = masks[t, old[1]] & {"d3": 7, "d14": 7, "d5": 7, "d7": 224}.get(kind, 255)
    if mask:
        lanes = tuple(i for i in range(8 if old[0] == "vload" else 1) if mask & (1 << i))
        row = (tuple(prior), kind, old, new, lanes)
        before_at[t].append(row)
        after_at[t2].append(row)
for h in (7, 8):
    slab = 2048 if args.tagged_parent else h + 2047
    p7_delta = h - 1 - build.s.anchor
    expect = {}
    count = Counter()

    def take(t, scratch, memory):
        for ref, kind, old, new, lanes in before_at[t]:
            addrs = scratch[old[2]].values
            assert addrs
            expect[ref] = {a: tuple(memory[a + i] for i in lanes) for a in addrs}

    abstract(before, h, take)

    def check(t, scratch, memory):
        for ref, kind, old, new, lanes in after_at[t]:
            narrow = old[0] == "vload" and new[0] == "load"
            assert not narrow or kind == "raw" and lanes == (7,)
            address = {
                "d3": lambda a: slab + parent_rows[rank[a - h]],
                "d5": lambda a: slab + ptr5[a - h],
                "d14": lambda a: slab + 5 + 8 * (12, 11, 14, 15, 4, 3, 6, 7)[rank[a - h]],
                "d7": lambda a: a + p7_delta,
                "raw": lambda a: a + (7 if narrow else 0),
            }[kind]
            datum = expect[ref]
            assert scratch[new[2]].values == {address(a) for a in datum}, (h, ref, kind)
            for a, words in datum.items():
                assert all(v.const is not None or v.origin is not None for v in words), (h, ref, kind, a)
                assert words == tuple(memory[address(a) + (0 if narrow else lane)] for lane in lanes), (h, ref, kind, a)
                count[kind] += 1

    abstract(after, h, check)
    print(h, dict(count), flush=True)
