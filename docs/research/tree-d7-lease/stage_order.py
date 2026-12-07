"""Match header-overlap D7 writes to native STORE slots after exact raw captures."""

import json
from collections import Counter
import argparse
from pathlib import Path
from geometry import z
from scripts.research.frozen_region import FrozenRegion

s = z.s
b = s.base
code, date = z.compose(s.executable, 3, 57)
g = FrozenRegion(code, (), start=0, stop=len(code))
p = argparse.ArgumentParser(description=__doc__)
p.add_argument("audit_dir", type=Path)
data = json.loads((p.parse_args().audit_dir / "779-7+-5.json").read_text())
last = min(date[ref[0]] for _, loads, _ in b.source_sites(b.tape).values() for ref in loads) - 1
batches = []
for block in range(-5, 507, 8):
    words = list(range(block, block + 8))
    t = data["stage"][str(block)]
    stage_offset = block + 5
    # Reuse original stage payload source field at the matched clock; its slot identity is uniquely determined by its old payload source.
    oref = s.stages[stage_offset]
    src = b.graph.slots[oref][2] + (stage_offset == 0)
    [i] = [i for i, op in enumerate(code[t].get("store", [])) if op[0] == "vstore" and op[2] == src]
    ref = (t, "store", i)
    raw_last = max(
        (
            row[0]
            for w in words
            for row in data["reads"][str(w)]
            if row[-1] and row[0] <= last and not (w < 0 and row[0] == 79)
        ),
        default=0,
    )
    rd = max(raw_last, t)
    source_words = (
        [src + lane - 1 for lane in (1, 2, 3, 5, 6, 7)]
        if stage_offset == 0
        else [src + lane for lane in (1, 2, 3, 5, 6, 7)]
    )
    if stage_offset == 0:
        assert all(w >= 0 for w in source_words)
    useful = min((r[0] for w in source_words for r in g.writers[w] if r[0] >= t), default=last)
    ready = max((r[0] + 1 for w in source_words if (r := g.source(w, t)) is not None), default=0)
    batches.append((block, t, rd, max(raw_last, ready), min(last, useful), ref))
fixed = Counter(t for t, _, _ in (r for *_, r in batches))
print("raw capture shifts", [(w, t, rd, dd) for w, t, rd, _, dd, _ in batches if rd > t])
print("late max", max(x[2] for x in batches))


def match(slots, *, fixed_windows, advance):
    used = {}

    def transfer(j, seen):
        _, _, original, ready, end, _ = batches[j]
        release = ready if advance else original
        for ref in slots:
            if release <= ref[0] <= (end if fixed_windows else last) and ref not in seen:
                seen.add(ref)
                if ref not in used or transfer(used[ref], seen):
                    used[ref] = j
                    return True
        return False

    for j in range(len(batches)):
        transfer(j, set())
    return used


for mode in ("old_store_slots", "all_store_holes"):
    slots = [
        (t, i)
        for t in range(last + 1)
        for i in range(fixed[t] if mode == "old_store_slots" else 2 - len(code[t].get("store", [])) + fixed[t])
    ]
    for scratch in (False, True):
        for advance in (False, True):
            used = match(slots, fixed_windows=scratch, advance=advance)
            report = {
                "mode": mode,
                "fixed_scratch_window": scratch,
                "advance_to_payload_release": advance,
                "matched": len(used),
                "unmatched_packets": [w for j, (w, *_) in enumerate(batches) if j not in used.values()],
            }
            print(json.dumps(report))
