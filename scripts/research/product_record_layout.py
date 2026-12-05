"""Search two nested binary lookup tables addressed with signed digits and one FMA per level."""

import argparse
from dataclasses import asdict, dataclass
from itertools import combinations, product
import json


@dataclass(frozen=True)
class Layout:
    origin: int
    first_addend_difference: int
    first_factors: tuple[int, int]
    second_factors: tuple[int, int]

    def rows(self):
        parents = {}
        children = {}
        for h, m, l in product(range(2), repeat=3):
            p = self.origin + h * self.first_addend_difference + self.first_factors[m] * (1 + l)
            parents[h, m, l] = p
            for a, b in product(range(2), repeat=2):
                children[h, m, l, a, b] = p + self.second_factors[a] * (1 + b)
        return parents, children


def measure(layout, parent_words, child_words, pack=8):
    if min(parent_words, child_words, pack) < 1 or max(parent_words, child_words) > 8:
        raise ValueError("expected positive dimensions and records that fit one vector load")
    parents, children = layout.rows()
    p = {i + j for i in parents.values() for j in range(parent_words)}
    c = {i + j for i in children.values() for j in range(child_words)}
    if len(p) != len(parents) * parent_words or len(c) != len(children) * child_words or p & c:
        raise ValueError("two live fields share a physical word")
    if min(p | c) != 0:
        raise ValueError("expected origin normalized to the first occupied word")
    pp = {i // pack for i in p}
    cp = {i // pack for i in c}
    return {
        "span": max(p | c) + 1,
        "read_span": max(*parents.values(), *children.values()) + 8,
        "occupied_packs": len(pp | cp),
        "mixed_packs": len(pp & cp),
        "parent_starts": list(parents.values()),
        "child_starts": list(children.values()),
    }


def pairs(limit, step):
    values = range(-(limit // step) * step, limit + 1, step)
    for a, b in combinations(values, 2):
        offsets = (a, 2 * a, b, 2 * b)
        if len(set(offsets)) == 4 and max(offsets) - min(offsets) < limit:
            yield a, b, offsets


def search(limit, alignment=1, parent_words=3, child_words=4):
    """Minimize occupied span. Report absence only within the requested bound.

    Swapping a conditional's arms or translating the whole table preserves its
    occupancy. alignment constrains differences between starts, so normalization
    to the first live word preserves it.
    """
    if min(limit, alignment, parent_words, child_words) < 1 or max(parent_words, child_words) > 8:
        raise ValueError("expected positive dimensions and fields that fit one vector load")
    footprint = 8 * parent_words + 32 * child_words
    if footprint > limit:
        return []
    choices = list(pairs(limit, alignment))
    first = []
    for a, b, offsets in choices:
        start = min(offsets)
        indices = sorted(i - start for i in offsets)
        first.append((indices[3], indices[1], indices[2], start, a, b))
    first.sort()
    best = limit
    results = []
    for f, g, offsets in choices:
        start = min(0, *offsets)
        group = ((1 << parent_words) - 1) << -start
        for i in offsets:
            group |= ((1 << child_words) - 1) << (i - start)
        if group.bit_count() != parent_words + 4 * child_words:
            continue
        width = group.bit_length()
        for distance, x1, x2, x0, a, b in first:
            if distance + width + alignment > best:
                break
            part = group | (group << x1) | (group << x2) | (group << distance)
            if part.bit_count() * 2 != footprint:
                continue
            span = width + distance
            for delta in range(alignment, best - span + 1, alignment):
                if part & (part << delta):
                    continue
                size = span + delta
                if size < best:
                    best = size
                    results.clear()
                results.append(Layout(-start - x0, delta, (a, b), (f, g)))
                break
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--alignment", type=int, default=1)
    parser.add_argument("--parent-words", type=int, default=3)
    parser.add_argument("--child-words", type=int, default=4)
    args = parser.parse_args()
    layouts = search(args.limit, args.alignment, args.parent_words, args.child_words)
    rows = [(layout, measure(layout, args.parent_words, args.child_words)) for layout in layouts]
    rows.sort(key=lambda row: (row[1]["mixed_packs"], row[1]["occupied_packs"], row[1]["read_span"]))
    print(
        json.dumps(
            dict(
                bounds=vars(args),
                optimal_layout_count=len(rows),
                witness=({**asdict(rows[0][0]), **rows[0][1]} if rows else None),
            )
        )
    )


if __name__ == "__main__":
    main()
