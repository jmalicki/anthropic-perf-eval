"""Price a three-pack snapshot spill in the free Indices gap on real #779."""

import argparse
from pathlib import Path
import json
from collections import defaultdict
from geometry import s, z
from release import releases
from scripts.research.frozen_region import FrozenRegion

p = argparse.ArgumentParser(description=__doc__)
p.add_argument("audit_dir", type=Path)
args = p.parse_args()
b = s.base
g = b.graph
code, dates = z.compose(s.executable, 3, 57)
index = FrozenRegion(code, (), start=0, stop=len(code))
retired = releases()["d3_d5"]
dropped = {
    (dates[t], e, j)
    for t, e, i in retired
    for j, slot in enumerate(code[dates[t]].get(e, ()))
    if slot == g.slots[t, e, i]
}
assert len(dropped) == 29
coords = (79, 87, 95)
early = (36, 38, 40)
reload = (834, 837, 842)
clock_before = (35, 36, 39)
remat = (809, 813, 815)
restore_addr = (818, 832, 867)
restore = (852, 853, 868)
origins = {w for x in coords for w in range(x, x + 8)}
assert all(len(code[t].get("alu", ())) < 12 for t in clock_before)
assert all(len(code[t].get("store", ())) < 2 for t in (*early, *restore))
assert all(len(code[t].get("load", ())) < 2 for t in reload)
assert all(not code[t].get("flow") for t in (*remat, *restore_addr))
early_xor = {35: (517, 1001), 36: (517, 1003), 39: (517, 1004)}
for h in (7, 8):
    layout = json.loads((args.audit_dir / f"779-{h}+3.json").read_text())
    needed_at = {}
    for q in range(len(code)):
        needed_at[q] = {h + int(w) for w, t in layout["stage"].items() if t < q <= layout["restore"][w]}
    row_for_word = {int(w): info for w, info in layout["reads"].items()}
    future = {k: max((r[0] for r in rs if r not in dropped), default=-1) for k, rs in index.versions.items()}
    effects = defaultdict(list)
    for r in index.effects:
        effects[r[0]].append(r)
    last = [-1] * 1536
    for i, p in enumerate(coords):
        for lane in range(8):
            w = p + lane
            assert row_for_word[w] and row_for_word[w][0][0] < early[i] <= int(layout["stage"][str(w)])
    records = []
    addresses = {}

    def capture(t, regs, _):
        now = {x.origin for i, x in enumerate(regs) if last[i] >= t}
        n = sum(x >= t for x in last)
        spill = {h + w for i, begin in enumerate(coords) if early[i] < t <= reload[i] for w in range(begin, begin + 8)}
        # Additional late pointers and register scratch: early ALU address lives one or two ticks,
        # late spill and restore pointers through their actual memory use.
        ep = sum(a < t <= b for a, b in zip(clock_before, early))
        lp = sum(a < t <= b for a, b in zip(remat, reload)) + sum(a < t <= b for a, b in zip(restore_addr, restore))
        needed = needed_at[t] - spill
        if t == 348:
            print("peak live spilled overlap", h, n, needed_at[t] & now & {h + q for q in origins})
        records.append((n + len(needed - now) + ep + lp, t, n, len(needed), ep + lp))
        if t in early_xor:
            a, j = early_xor[t]
            pos = clock_before.index(t)
            assert regs[a].const ^ regs[j].const == h + 2047 + coords[pos] + 1
        if t in remat:
            assert regs[s.spare].const == h + 2047 + 504
        if t in (*early, *clock_before, *remat, *restore_addr):
            addresses[t] = (regs[s.spare].const, regs[325].const, regs[1001].const)
        for r in effects[t]:
            if r in dropped:
                continue
            for w in index.effects[r][0]:
                last[w] = future.get((w, r), -1)

    b.prove(code, h, observe=capture)
    print("spilled most demanding clocks", h, sorted(records, reverse=True)[:20])
    print("spot operands", addresses)
