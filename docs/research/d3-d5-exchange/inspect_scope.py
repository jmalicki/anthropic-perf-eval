from pathlib import Path
import sys
from collections import defaultdict

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "docs/research/shared-d7-staging")]
import shared_stage as s
from verification.scratch_lane_demand import load_demand

base = s.base
g = base.graph
mask = load_demand(base.tape)
data, final, footprint = base.merge_profiles(s.profiles)
bank_stores = {st for (ref, _), links in data.items() if ref in base.bank for st, _ in links}
d5 = {g.source(g.slots[r][2], r[0]) for r in bank_stores}
d3sets = [
    {
        r
        for r, a in p.items()
        if r[1] == "load"
        and g.slots[r][0] == "vload"
        and a == {h + w for w in (255, 260, 265, 270, 275, 280, 295, 300)}
    }
    for h, p in s.profiles
]
assert d3sets[0] == d3sets[1] and len(d3sets[0]) == 512 and len(d5) == 256
d3 = d3sets[0]
stores5 = {st for (ref, i), links in data.items() if ref in d5 and i < 5 for st, _ in links}
stores3 = {
    st for (ref, i), links in data.items() if ref in d3 and mask[ref[0], g.write[ref][0]] & (1 << i) for st, _ in links
}
assert len(stores3) == 5 and len(stores5) == 24
families = {"d3": (d3, stores3, 2047 - 15), "d5": (d5, stores5, 2047 - 15)}


def stage_mapping():
    header = 7
    p = dict(s.profiles)[header]
    stages = {a + i: (r, i) for r in stores5 for a in p[r] for i in range(8)}
    domains = {tuple(sorted(p[r])) for r in d5}
    assert len(domains) == 1
    rows = {}
    for addr in next(iter(domains)):
        fields = []
        for i in range(5):
            r, lane = stages[addr + i]
            word = g.slots[r][2] + lane
            origin = g.source(word, r[0])
            fields.append(
                dict(vstore=r, store_lane=lane, source=origin, source_lane=word - g.write[origin][0], scratch=word)
            )
        rows[addr - header] = fields
    return rows


def prior_reuse():
    refs = stores3 | stores5
    p7 = dict(s.profiles)[7]
    offsets = {r: next(iter(p7[r])) - 7 - 15 for r in refs}
    rows = defaultdict(list)
    for r in refs:
        rows[r[0]].append(r)
    hits = {r: set(range(1536)) for r in refs}
    for h, _ in s.profiles:

        def observe(t, sc, mem):
            if t in rows:
                available = defaultdict(set)
                for w, v in enumerate(sc):
                    if v.const is not None:
                        available[v.const].add(w)
                for r in rows[t]:
                    hits[r] &= available[h + 2047 + offsets[r]]

        base.prove(base.tape, h, observe=observe)
    stage = set(s.producers.values())
    return {
        off: dict(
            store=r,
            exact_stage=any(g.source(w, r[0]) == s.producers[off] for w in hits[r]),
            independent=any(g.source(w, r[0]) not in stage for w in hits[r]),
        )
        for r, off in sorted(offsets.items(), key=lambda item: item[1])
    }


if __name__ == "__main__":
    import json

    print(json.dumps(dict(d5=stage_mapping(), reuse=prior_reuse()), sort_keys=True, indent=2))
