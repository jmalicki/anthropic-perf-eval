"""Enumerate a two-instruction vector grammar using packed modulo-eight truth tables."""

import itertools


def search(slab):
    # Three bits per output, with padding to avoid carries on packed addition.
    # Every mod-8 expression agrees with its word semantics on the low three bits.
    env = [(a, h, l) for a in range(8) for h in range(2) for l in range(2)]
    target = tuple((4 * a + 33 - 3 * slab - 6 * h - 3 * l) % 8 for a, h, l in env)

    def pack(values):
        return sum(x << (6 * i) for i, x in enumerate(values))

    mask = pack([7] * 32)
    pred = [pack([7 if e[i] else 0 for e in env]) for i in (1, 2)]
    goal = pack(target)
    leaves = [pack([e[i] for e in env]) for i in range(3)] + [pack([v] * 32) for v in range(8)]

    def mul(a, b):
        m = pack([1] * 32)
        return (((a & m) * 7 & b) + ((((a >> 1) & m) * 7 & b) << 1) + ((((a >> 2) & m) * 7 & b) << 2)) & mask

    def ops(vals, focus=None):
        for a, b in itertools.product(vals, repeat=2):
            if focus is None or focus in (a, b):
                yield (a + b) & mask
                yield (a + (mask ^ b) + ones) & mask
                yield a ^ b
                yield a & b
                yield a | b
                for p in pred:
                    yield (a & p) | (b & (mask ^ p))
            if focus is None or focus in (a, b):
                cs = vals
            else:
                cs = (focus,)
            ab = mul(a, b)
            for c in cs:
                yield (ab + c) & mask

    ones = pack([1] * 32)
    universe = set(ops(leaves))
    if (
        len(universe) != 345
        or goal in universe
        or goal in leaves
        or any(goal in ops(leaves + [u], u) for u in universe)
    ):
        raise ValueError("the two-issue exclusion did not reproduce")
    print(f"slab {slab}: 345 distinct one-operation tables, no two-operation expression")


if __name__ == "__main__":
    for s in (2054, 2055):
        search(s)
