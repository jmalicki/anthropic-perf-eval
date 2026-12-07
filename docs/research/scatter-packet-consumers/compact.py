"""Reorder source bundles under both layouts' conservative memory and scratch dependencies."""

from collections import Counter, defaultdict
from frame import prove
from scripts.inspect_schedule import slot_effects
import problem


def schedule(code, *, dead_sink_offset=None):
    access = []
    for header in (7, 8):
        events = []
        definite = []
        prove(code, header, events, definite_writes=definite)
        if dead_sink_offset is not None:
            sink = header + dead_sink_offset
            writes = [i for i, (_, w) in enumerate(events) if sink in w]
            reads = [i for i, (r, _) in enumerate(events) if sink in r]
            if len(writes) < 3 or not reads or max(reads) >= writes[0]:
                raise ValueError("sink must be read only before its first overwritten version")
            if sink not in definite[writes[-1]]:
                raise ValueError("missing final sink restoration")
            # prove() already checked that the original protected word is restored.
            # Give each intermediate writer a private token, bounded by the
            # last snapshot/read and final writer. This removes only dead WAWs.
            for i in writes[:-1]:
                token = ("dead sink", i)
                events[i][1].remove(sink)
                events[i][1].add(token)
                for j in reads:
                    events[j][0].add(token)
                events[writes[-1]][1].add(token)
        access.append(events)
    writers = {}
    readers = defaultdict(set)
    out = []
    dates = []
    usage = []
    for t, b in enumerate(code):
        R = set()
        W = set()
        for e, slots in b.items():
            for sl in slots:
                w, r = slot_effects(e, sl)
                R.update(("s", x) for a, n in r for x in range(a, a + n))
                W.update(("s", x) for a, n in w for x in range(a, a + n))
        for layout, events in enumerate(access):
            R.update((layout, x) for x in events[t][0])
            W.update((layout, x) for x in events[t][1])
        # RAW and WAW need a previous bundle. Earlier readers may share the
        # later writer's bundle because reads see the pre-bundle state.
        date = max((dates[writers[x]] + 1 for x in R | W if x in writers), default=0)
        date = max(date, max((dates[j] for x in W for j in readers[x]), default=0))
        while date < len(out) and any(usage[date][e] + len(slots) > problem.SLOT_LIMITS[e] for e, slots in b.items()):
            date += 1
        if date == len(out):
            out.append(defaultdict(list))
            usage.append(Counter())
        for e, slots in b.items():
            out[date][e] += slots
            usage[date][e] += len(slots)
        for x in W:
            writers[x] = t
            readers[x].clear()
        for x in R - W:
            readers[x].add(t)
        dates.append(date)
    return [dict(b) for b in out]
