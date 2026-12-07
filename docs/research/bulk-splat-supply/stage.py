"""Screen explicit eight stores and one existing spare reload on the tagged tape."""

from pathlib import Path
import json, sys
from screens import traces, key
from scripts.research.frozen_region import FrozenRegion


def scan(t):
    g = FrozenRegion(t, [], start=0, stop=len(t))
    reload_tick = next(i for i, bundle in enumerate(t) if len(bundle.get("load", ())) < 2)
    stop = max(i for i, bundle in enumerate(t) if any(op[0] == "vbroadcast" for op in bundle.get("valu", ())))
    states = [traces(t, max(stop, reload_tick), h) for h in (7, 8)]
    addr = []
    for a, b in zip(*states):
        m = {}
        for j, (x, y) in enumerate(zip(a, b)):
            if x.const is not None and y.const is not None:
                m[x.const, y.const] = j
        addr.append(m)
    output = []
    for i, b in enumerate(t):
        for k, op in enumerate(b.get("valu", [])):
            if op[0] != "vbroadcast":
                continue
            _, dst, s = op
            ref = (i, "valu", k)
            uses = [j for w in range(dst, dst + 8) for j in g.versions[w, ref]]
            if not reload_tick < min(u[0] for u in uses):
                continue
            target = tuple(key(z[i][s]) for z in states)
            choices = []
            for at, local in addr[reload_tick]:
                if not (2054 <= at <= 2302 and 2055 <= local <= 2303):
                    continue
                delta = local - at
                avail = [[] for _ in range(8)]
                for j in range(reload_tick):
                    if len(t[j].get("store", [])) >= 2:
                        continue
                    for lane in range(8):
                        a = addr[j].get((at + lane, at + lane + delta))
                        if a is None:
                            continue
                        src = next(
                            (
                                p
                                for p in range(1536)
                                if (j <= i or not dst <= p < dst + 8)
                                and all(key(z[j][p]) == v for z, v in zip(states, target))
                            ),
                            None,
                        )
                        if src is not None:
                            avail[lane].append((j, a, src))
                choices.append((sum(bool(row) for row in avail), at, delta))
            output.append((i, target, sorted(choices, reverse=True)[:3]))
    return output


if __name__ == "__main__":
    print(json.dumps(scan(json.loads(Path(sys.argv[1]).read_bytes()))))
