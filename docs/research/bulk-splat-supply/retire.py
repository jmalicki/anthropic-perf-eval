from collections import Counter
import json, sys
from pathlib import Path
from scripts.research.frozen_region import FrozenRegion


def analyze(t):
    g = FrozenRegion(t, [], start=0, stop=len(t))
    dead = {r for r in g.effects if t[r[0]][r[1]][r[2]][0] == "vbroadcast"}
    original = dead.copy()
    queue = list(dead)
    while queue:
        d = queue.pop()
        for w in g.effects[d][1]:
            r = g.source(w, d[0])
            if r is None or r in dead:
                continue
            op = t[r[0]][r[1]][r[2]]
            if r[1] == "load" and op[0] != "const":
                continue
            writes = g.effects[r][0]
            if writes and all(reader in dead for j in writes for reader in g.versions[j, r]):
                dead.add(r)
                queue.append(r)
    return [(r, t[r[0]][r[1]][r[2]]) for r in sorted(dead - original)]


if __name__ == "__main__":
    print(json.dumps(analyze(json.loads(Path(sys.argv[1]).read_bytes()))))
