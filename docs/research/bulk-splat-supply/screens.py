"""Find native scratch windows that already contain part of a demanded broadcast."""

import json
from pathlib import Path
import sys
from hashlib import sha256
from scripts.research.frame_provenance import Word, constant, bundle_effect, commit, N


def traces(tape, limit, h):
    i = h + 2047
    hdr = [16, 2047, 256, 10, h, i, i + 256, i + 512][:h]
    mem = [constant(v) for v in hdr] + [constant(0) if i <= a < i + 256 else Word(origin=a) for a in range(h, i + 512)]
    s = [constant(0)] * N
    states = []
    for t, b in enumerate(tape[: limit + 1]):
        states.append(tuple(s))
        event = bundle_effect(b, s, mem, tick=t)
        commit(event, s, mem)
    return states


def key(w):
    if w.const is not None:
        return ("k", w.const)
    if w.origin is not None:
        return ("m", w.origin, w.mask)
    return None


def analyze(tape):
    refs = [
        (t, k, d, s)
        for t, b in enumerate(tape)
        for k, (op, d, s, *_) in enumerate(b.get("valu", []))
        if op == "vbroadcast"
    ]
    top = max(t for t, *_ in refs)
    z = [traces(tape, top, h) for h in [7, 8]]
    rows = []
    seen = {}
    for t, k, d, s in refs:
        want = tuple(key(x[t][s]) for x in z)
        hits = []
        if all(v is not None for v in want):
            for t0 in range(t + 1):
                pos = [i for i, (a, b) in enumerate(zip(z[0][t0], z[1][t0])) if (key(a), key(b)) == want]
                if not pos:
                    continue
                best = max(sum(abs(i - j) < 8 and j >= i for j in pos) for i in pos)
                hits.append((t0, best))
        same = [m for t0, m in hits if t0 == t]
        rows.append(
            dict(
                t=t,
                d=d,
                s=s,
                want=want,
                at=max(same, default=1),
                before=max([m for t0, m in hits], default=1),
                prior_provider=seen.get(want) if all(v is not None for v in want) else None,
            )
        )
        seen[want] = (t, k)
    digest = sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()
    return dict(digest=digest, sites=rows)


if __name__ == "__main__":
    raw = json.loads(Path(sys.argv[1]).read_bytes())
    print(json.dumps(analyze(raw["instrs"] if isinstance(raw, dict) else raw), indent=2))
