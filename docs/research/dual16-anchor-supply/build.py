"""Promote the native one-anchor path using the dead interval of an existing bank."""

import copy
from collections import defaultdict, Counter
from suppliers import audit
from constants import profile
import problem


def lower(tape, count=10):
    g, groups = audit(tape, problem, 123)
    selected = dict(sorted(groups.items())[-count:])
    assert 0 < count <= len(groups)
    start = min(a[0] + 1 for line in selected.values() for a, *_ in line)
    end = max(a[0] for a in selected)
    p7 = profile(tape, 7)
    p8 = profile(tape, 8)

    def pair_addresses(t, n):
        return sorted(set(p7[t].get(n, ())) & set(p8[t].get(n, ())))

    def deadrange(t0, t1, width, blocked):
        for b in range(1537 - width):
            wr = range(b, b + width)
            if any(
                x in blocked
                or any(t0 <= w[0] <= t1 for w in g.writers[x])
                or any(r[0] >= t0 for r in g.edges[x, g.source(x, t0)])
                for x in wr
            ):
                continue
            return b
        raise ValueError((t0, t1, width))

    staged = copy.deepcopy(tape)
    before = defaultdict(list)
    # Seed each target address once for the five consecutive transactions.
    # Reuse the preserved bank base and materialize successive lane addresses.
    bank = 47
    setups = []
    address_by_ref = {}
    occupied = []
    ordered = list(selected)
    for k in range(0, count, 5):
        chunk = ordered[k : k + 5]
        from_tick = min(a[0] + 1 for ref in chunk for a, *_ in selected[ref])
        through_tick = max(a[0] + 1 for ref in chunk for a, *_ in selected[ref]) + 8
        address = []
        blocked = set()
        stats = Counter()
        for i in range(8):
            live = [
                x
                for x in pair_addresses(from_tick, bank + i)
                if not any(from_tick <= w[0] <= through_tick for w in g.writers[x])
            ]
            if live:
                address.append(live[0])
                continue
            born = from_tick - 1
            b = deadrange(
                born,
                through_tick,
                1,
                blocked | {word for lo, hi, word in occupied if lo <= through_tick and born <= hi},
            )
            address.append(b)
            blocked.add(b)
            occupied.append((born, through_tick, b))
            ones = sorted(set(p7[born].get(1 - 7, ())) & set(p8[born].get(1 - 8, ())))
            assert ones
            before[born].append({"alu": [["+", b, address[-2], ones[0]]]})
            stats["alu"] += 1
        for ref in chunk:
            address_by_ref[ref] = address
        setups.append(dict(first=from_tick, end=through_tick, addresses=address, setup=dict(stats)))
    used_scratch = []
    record = []
    for high, line in selected.items():
        address = address_by_ref[high]
        t = high[0]
        captures = []
        for i, (packet, _, word, death, _) in enumerate(line):
            # Insert the extra stores before register overwrite (a pre-bundle
            # read can share the overwrite date). Add a bundle only when the
            # native two-store engine has no slot in the entire legal window.
            placed = False
            for tick in range(packet[0] + 1, min(death, t - 2) + 1):
                if len(staged[tick].get("store", [])) < 2:
                    staged[tick].setdefault("store", []).append(["store", address[i], word + 1])
                    placed = True
                    break
            if not placed:
                tick = packet[0] + 1
                before[tick].append({"store": [["store", address[i], word + 1]]})
            captures.append(tick)
        lo = max(captures) + 1
        nextcap = min([a[0] + 1 for ref, other in selected.items() if ref[0] > t for a, *_ in other] + [t])
        available = [tick for tick in range(lo, min(nextcap, t)) if len(staged[tick].get("load", [])) < 2]
        tick = available[0] if available else lo
        assert lo <= tick < nextcap
        (low,) = g.uses[high]
        scratch = deadrange(
            tick,
            low[0],
            8,
            {w for lo_, hi_, w in occupied if lo_ <= low[0] and hi_ >= tick}
            | {w for start_, end_, b in used_scratch if start_ <= t and end_ >= tick for w in range(b, b + 8)},
        )
        used_scratch.append((tick, low[0], scratch))
        load = ["vload", scratch, address[0]]
        if available:
            staged[tick].setdefault("load", []).append(load)
        else:
            before[tick].append({"load": [load]})
        original = g.slots[high]
        staged[t]["valu"].remove(original)
        _, dst, cond, _, normal = original
        replacement = ["vselect", scratch, cond, scratch, normal]
        original_low = g.slots[low]
        assert original_low[-1] == dst
        idx = staged[low[0]][low[1]].index(original_low)
        staged[low[0]][low[1]][idx] = [*original_low[:-1], scratch]
        if staged[t].get("flow"):
            before[t].append({"flow": [replacement]})
        else:
            staged[t].setdefault("flow", []).append(replacement)
        record.append(dict(high=t, writes=captures, reload=tick, scratch=scratch))
    result = []
    for t, b in enumerate(staged):
        result.extend(before[t])
        result.append(b)
    return result, dict(start=start, end=end, setups=setups, groups=record)
