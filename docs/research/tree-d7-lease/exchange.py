"""Check native D5 table relocation timing and readers and an adjacent D3 gap in the vacated D7 slab."""

from collections import Counter, defaultdict
from geometry import s
from release import d3_reads
from verification.scratch_lane_demand import load_demand

base = s.base
g = base.graph
mask = load_demand(base.tape)
ds, _, _ = base.merge_profiles(s.profiles)
bank_stores = {r for (ref, i), ls in ds.items() if ref in base.bank for r, _ in ls}
d5 = {g.source(g.slots[r][2], r[0]) for r in bank_stores}
target_stores = {r for (ref, lane), links in ds.items() if ref in d5 and lane < 5 for r, _ in links}
d3 = d3_reads(7)
d3_stores = {
    store
    for (ref, lane), links in ds.items()
    if ref in d3 and mask[ref[0], g.write[ref][0]] & (1 << lane)
    for store, _ in links
}
print("d5 source stores", len(target_stores), Counter(g.slots[r][0] for r in target_stores))
for h, p in s.profiles:
    footprints = defaultdict(set)
    other_loads = defaultdict(set)
    deps, last = base.versions(p)
    for r in target_stores:
        for a in p[r]:
            for i in range(8 if g.slots[r][0] == "vstore" else 1):
                footprints[r].add(a + i)
    lo = min(min(a) for a in footprints.values())
    hi = max(max(a) for a in footprints.values()) + 1
    d5all = {a + lane for r in d5 for a in p[r] for lane in range(8)}
    delta = h + 2047 - lo
    after = defaultdict(list)
    since = defaultdict(list)
    for r, words in footprints.items():
        for w in words:
            after[w + delta].append(r)
    for (r, lane), links in deps.items():
        if r not in d5 and mask[r[0], g.write[r][0]] & (1 << lane):
            for st, l in links:
                if st in target_stores:
                    other_loads[r].add((st, l))

    def capture(t, scratch, memory):
        for i, (op, dst, src, *_) in enumerate(base.tape[t].get("load", [])):
            if op == "const":
                continue
            for a in scratch[src].values:
                for lane in range(8 if op == "vload" else 1):
                    w = a + lane
                    if not (h + 2047 + 256 <= w < h + 2047 + 512) or not mask[t, dst] & (1 << lane):
                        continue
                    v = memory[w]
                    if v.origin == w and not v.mask:
                        since[w].append((t, i))

    base.prove(base.tape, h, observe=capture)
    hits = {
        w: (sorted(after[w]), sorted(since[w])) for w in after if any(r[0] < t for r in after[w] for t, _ in since[w])
    }
    print(
        "header",
        h,
        "lo/hi",
        lo - h,
        hi - h,
        "writer words",
        len({w for x in footprints.values() for w in x}),
        "t",
        min(r[0] for r in target_stores),
        max(r[0] for r in target_stores),
        "d5 last",
        max(r[0] for r in d5),
    )
    print(
        "other loads",
        len(other_loads),
        Counter(len(p[r]) for r in other_loads),
        "writers shared",
        len({r for ds in other_loads.values() for r, _ in ds}),
    )
    print(
        "initial value hits",
        len(hits),
        "first-last reader held",
        min((t for rs in since.values() for t, _ in rs), default=None),
        max((t for rs in since.values() for t, _ in rs), default=None),
        "greatest covered input read",
        max((t for w, rs in since.items() if w in after for t, _ in rs), default=None),
    )
    covered = {w + delta - h - 2047 for w in d5all} | {
        w + delta - h - 2047 for refs in footprints.values() for w in refs
    }
    holes = sorted(set(range(512)) - covered)
    intervals = []
    for w in holes:
        if not intervals or w != intervals[-1][1] + 1:
            intervals.append([w, w])
        else:
            intervals[-1][1] = w
    print(
        "gaps >=8",
        [(a, b, b - a + 1) for a, b in intervals if b - a + 1 >= 8],
        "hit relative",
        sorted(w - h - 2047 for w in hits),
    )
    d3_scope = {a + i for ref in d3 for a in p[ref] for i in range(8)}
    d3_scope.update(a + i for ref in d3_stores for a in p[ref] for i in range(8 if g.slots[ref][0] == "vstore" else 1))
    earliest = min(d3_scope)
    d3_relative = {a - earliest + 176 for a in d3_scope}
    assert not d3_relative & covered and max(d3_relative) < 256
    shared = {
        ref
        for (ref, lane), links in deps.items()
        if ref not in d3 and mask[ref[0], g.write[ref][0]] & (1 << lane)
        for st, _ in links
        if st in d3_stores
    }
    print(
        "D3 source span",
        earliest - h,
        max(d3_scope) + 1 - h,
        "shifted",
        min(d3_relative),
        max(d3_relative) + 1,
        "native store slots",
        len(d3_stores),
        "other source readers",
        len(shared),
        "D3 table write/read end",
        max(ref[0] for ref in d3_stores),
        max(ref[0] for ref in d3),
    )
