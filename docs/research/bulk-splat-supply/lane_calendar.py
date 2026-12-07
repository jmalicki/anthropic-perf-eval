import sys, json
from collections import defaultdict
from pathlib import Path
from screens import traces, key
from scripts.research.frozen_region import FrozenRegion
from bisect import bisect_left


def best(xs):
    xs = sorted(xs)
    return max((bisect_left(xs, x + 8) - i for i, x in enumerate(xs)), default=0)


def analyze(t):
    g = FrozenRegion(t, [], start=0, stop=len(t))
    offers = []
    for i, b in enumerate(t):
        for k, op in enumerate(b.get("valu", [])):
            if op[0] != "vbroadcast":
                continue
            ref = (i, "valu", k)
            _, d, s = op
            uses = [sorted(g.versions[w, ref]) for w in range(d, d + 8)]
            demanded = [set(readers) for readers in uses if readers]
            joint = set.intersection(*demanded)
            assert joint, "all demanded words must feed at least one common original instruction"
            first = min(j[0] for j in joint)
            offers.append((ref, d, s, uses, first))
    top = max(o[-1] for o in offers)
    states = [traces(t, top, h) for h in (7, 8)]
    want = {tuple(key(z[i][s]) for z in states) for (i, _, k), d, s, uses, first in offers}
    hits = defaultdict(lambda: defaultdict(list))
    for time in range(top + 1):
        for a, ww in enumerate(zip(*[z[time] for z in states])):
            v = tuple(map(key, ww))
            if v in want:
                hits[v][time].append(a)
    holes = [i for i, b in enumerate(t) for _ in range(2 - len(b.get("load", [])))]
    rows = []
    for (i, _, k), d, s, uses, first in offers:
        v = tuple(key(z[i][s]) for z in states)
        seen = set()
        lastmax = 0
        allmax = 0
        for time, ww in hits[v].items():
            if time > first:
                continue
            independent = [a for a in ww if time <= i or not d <= a < d + 8]
            seen.update(independent)
            n = best(independent)
            if time <= i:
                lastmax = max(lastmax, n)
            allmax = max(allmax, n)
        live = [n for n, u in enumerate(uses) if u]
        rows.append(
            dict(
                issue=i,
                first=first,
                live=live,
                simultaneous=allmax,
                anytime=best(seen),
                pre_issue=lastmax,
                literal=all(q[0] == "k" for q in v) and v[0] == v[1],
                feasible_slots=[h for h in holes if h < first],
                src=v,
            )
        )
    return rows


if __name__ == "__main__":
    print(json.dumps(analyze(json.loads(Path(sys.argv[1]).read_bytes())), indent=2))
