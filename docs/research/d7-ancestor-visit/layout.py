"""Three packet visits covering every payload between depths three and eight."""

from functools import cache
from itertools import permutations


def key(depth, rank):
    return (1 << depth) - 1 + rank


def physical_blocks():
    blocks = [60, 61, 62]
    for rank in range(4):
        blocks.append(15 * rank + 14)
    for rank in range(8):
        blocks.append(15 * (rank // 2) + 7 * (rank % 2))
    for rank in range(16):
        blocks.append(blocks[key(3, rank // 2)] + 3 + 3 * (rank % 2))
    for rank in range(32):
        blocks.append(blocks[key(4, rank // 2)] - 2 + rank % 2)
    assert sorted(blocks) == list(range(63))
    return blocks


def anchor(rank6):
    rank5 = rank6 // 2
    if rank6 % 2 == 0:
        return key(4, rank5 // 2)
    tail = rank5 % 4
    if tail < 2:
        return key(2, rank5 // 8)
    return key(1, rank5 // 16) if tail == 2 else key(0, 0)


def payloads():
    records = [[] for _ in range(63)]
    for tile in range(8):
        early = records[key(3, tile)]
        early.extend([key(3, tile), key(4, 2 * tile), key(4, 2 * tile + 1)])
        for sub in range(4):
            rank5 = 4 * tile + sub
            middle = records[key(5, rank5)]
            middle.extend([key(5, rank5), key(6, 2 * rank5), key(6, 2 * rank5 + 1)])
            for branch in range(2):
                rank6 = 2 * rank5 + branch
                children = [key(8, 4 * rank6 + i) for i in range(4)]
                middle.extend([key(7, 2 * rank6), key(7, 2 * rank6 + 1)])
                if branch:
                    middle.append(children.pop(0))
                    count = 1 + (sub == 3)
                    early.extend(children[:count])
                    children = children[count:]
                records[anchor(rank6)].extend(children)
    assert all(len(row) == 8 for row in records)
    assert sorted(word for row in records for word in row) == list(range(7, 511))
    return records


def terminals(records, depth):
    result = {}
    for rank in range(1 << depth):
        visits = [key(3, rank >> (depth - 3))]
        if depth >= 5:
            visits.append(key(5, rank >> (depth - 5)))
        if depth >= 7:
            visits.append(anchor(rank >> (depth - 6)))
        node = key(depth, rank)
        result[rank] = next((v, records[k].index(node)) for v, k in enumerate(visits) if node in records[k])
    return result


def decision_tree(depth, fields, order):
    @cache
    def build(ranks, level):
        values = {fields[r] for r in ranks}
        if len(values) == 1:
            return next(iter(values))
        bit = order[level]
        low, high = [build(tuple(r for r in ranks if (r >> bit) & 1 == value), level + 1) for value in (0, 1)]
        return low if low == high else (depth - bit - 1, low, high)

    return build(tuple(fields), 0)


def gates(tree):
    if len(tree) == 2:
        return set()
    return {tree} | gates(tree[1]) | gates(tree[2])


def synthesize():
    records = payloads()
    roots = []
    for depth in range(3, 9):
        fields = terminals(records, depth)
        active = [b for b in range(depth) if any(fields[r] != fields[r ^ (1 << b)] for r in fields)]
        choices = (decision_tree(depth, fields, order) for order in permutations(active))
        roots.append(min(choices, key=lambda tree: len(gates(tree))))
    return roots
