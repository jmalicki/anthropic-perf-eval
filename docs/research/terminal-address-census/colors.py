from collections import defaultdict


def allocate(sites, intervals, budget):
    roots = {}

    def root(token):
        roots.setdefault(token, token)
        while roots[token] != token:
            roots[token] = roots[roots[token]]
            token = roots[token]
        return token

    for row in sites:
        for record in row.values():
            for _, tokens in record.operands:
                for token in tokens:
                    roots[root(token)] = root(tokens[0])
    groups = defaultdict(list)
    for token in roots:
        groups[root(token)].append(token)
    profiles, activity = [], defaultdict(int)
    for tokens in groups.values():
        first = min(intervals[t][0] for t in tokens)
        width = max(intervals[t][0] for t in tokens) - first + 1
        masks = [0] * width
        for token in tokens:
            addr, birth, death = intervals[token]
            mask = ((1 << (death - birth + 1)) - 1) << birth
            if masks[addr - first] & mask:
                raise ValueError("overlapping versions within a component")
            masks[addr - first] |= mask
            activity[birth] += 1
            activity[death + 1] -= 1
        lo = min(intervals[t][1] for t in tokens)
        hi = max(intervals[t][2] for t in tokens)
        area = sum(m.bit_count() for m in masks)
        profiles.append((first, masks, tokens, lo, hi, area, width))
    live = peak = 0
    for _, delta in sorted(activity.items()):
        live += delta
        peak = max(peak, live)
    print(
        "allocation components/live floor/widest",
        len(profiles),
        peak,
        max(p[6] for p in profiles),
        flush=True,
    )
    ranks = (
        lambda p: (-p[6], -p[5]),
        lambda p: (-p[5], -p[6]),
        lambda p: (p[3], -p[6], p[4]),
        lambda p: (-p[6], p[3], p[4]),
        lambda p: (-(p[4] - p[3]), -p[5]),
        lambda p: (-p[6], -(p[4] - p[3]), p[3]),
        lambda p: (-p[5] / p[6], -p[6]),
    )
    for i, key in enumerate(ranks):
        assigned, occupied = {}, [0] * budget
        for first, masks, tokens, *_ in sorted(profiles, key=key):
            for base in range(budget - len(masks) + 1):
                if any(occ & m for occ, m in zip(occupied[base : base + len(masks)], masks)):
                    continue
                for j, m in enumerate(masks):
                    occupied[base + j] |= m
                for token in tokens:
                    assigned[token] = base + intervals[token][0] - first
                break
            else:
                break
        else:
            print("allocation picked", i, max(assigned.values()) + 1, flush=True)
            return assigned
        print("allocation missed", i, len(assigned), len(masks), flush=True)
    raise ValueError("no valid coloring in tested deterministic orders")
