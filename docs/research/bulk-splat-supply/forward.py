"""Rebind every eligible broadcast read to an independently present equal vector or scalar."""

import json, sys
from collections import defaultdict
from pathlib import Path
from copy import deepcopy
from screens import traces, key
from scripts.research.frozen_region import FrozenRegion


def fields(eng, slot):
    op = slot[0]
    if eng == "store":
        return [(1, 1), (2, 8 if op == "vstore" else 1)]
    if eng == "load":
        if op == "const":
            return []
        if op == "load_offset":
            raise ValueError("unsupported offset addressing")
        return [(2, 1)]
    if eng == "flow" and op == "add_imm":
        return [(2, 1)]
    return [(p, 8 if eng == "valu" and op != "vbroadcast" or op == "vselect" else 1) for p in range(2, len(slot))]


def plans(t):
    g = FrozenRegion(t, [], start=0, stop=len(t))
    states = [traces(t, len(t) - 1, h) for h in (7, 8)]
    bytime = defaultdict(dict)
    splats = [
        (i, "valu", k) for i, b in enumerate(t) for k, slot in enumerate(b.get("valu", [])) if slot[0] == "vbroadcast"
    ]
    for ref in splats:
        i, _, k = ref
        _, d, s = t[i]["valu"][k]
        target = tuple(key(z[i][s]) for z in states)
        assert all(v is not None for v in target)
        for w in range(d, d + 8):
            for u in g.versions[w, ref]:
                bytime[u[0]][target] = None
    # Index only needed exact, dual-ABI singleton constants or initial-memory XOR tags.
    for time, targets in bytime.items():
        locations = defaultdict(set)
        for a, pair in enumerate(zip(states[0][time], states[1][time])):
            target = tuple(map(key, pair))
            if target in targets:
                locations[target].add(a)
        bytime[time] = locations

    def tryset(dead):
        patch = {}
        for ref in sorted(dead):
            i, _, k = ref
            _, d, s = t[i]["valu"][k]
            target = tuple(key(z[i][s]) for z in states)
            uses = {u for w in range(d, d + 8) for u in g.versions[w, ref]}
            for u in sorted(uses):
                if u in dead:
                    continue
                time, e, j = u
                slot = t[time][e][j]
                locs = bytime[time][target]
                for pos, width in fields(e, slot):
                    a = slot[pos]
                    owners = [g.source(w, time) for w in range(a, a + width)]
                    if ref not in owners:
                        continue
                    if any(owner != ref for owner in owners):
                        return None
                    src = next(
                        (
                            a
                            for a in sorted(locs)
                            if all(a + l in locs and g.source(a + l, time) not in dead for l in range(width))
                        ),
                        None,
                    )
                    if src is None:
                        return None
                    patch[u, pos] = src
        return patch

    eligible = [r for r in splats if tryset({r}) is not None]
    patch = tryset(set(eligible))
    assert patch is not None
    out = deepcopy(t)
    moved = []
    for ref in splats:
        if ref in eligible:
            continue
        i, e, k = ref
        _, d, s = t[i][e][k]
        source = g.source(s, i)
        if source is None:
            continue
        j, engine, slot = source
        if t[j][engine][slot][0] != "const" or g.versions[s, source] != [ref]:
            continue
        live = [a for a in range(d, d + 8) if g.versions[a, ref]]
        if len(live) != 1:
            continue
        a = live[0]
        if any(j <= w[0] < i for w in g.writers[a]) or any(j < r[0] <= i for r in g.readers[a]):
            continue
        if any(target == a and j < u[0] <= i for (u, _), target in patch.items()):
            continue
        out[j][engine][slot][1] = a
        moved.append(ref)

    for ((i, e, k), pos), src in patch.items():
        out[i][e][k][pos] = src
    for i, e, k in sorted(eligible + moved, reverse=True):
        del out[i][e][k]
    return out, dict(eligible=eligible, relocated=moved, patched_operands=len(patch), sites=len(splats))


if __name__ == "__main__":
    out, info = plans(json.loads(Path(sys.argv[1]).read_bytes()))
    print(json.dumps(info))
    if len(sys.argv) > 2:
        Path(sys.argv[2]).write_text(json.dumps(out))
