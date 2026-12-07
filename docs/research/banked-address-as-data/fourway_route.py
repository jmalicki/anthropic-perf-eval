"""Exhaust one-lane routing, then every 8-lane p,q pair on two ABIs."""

from itertools import product
from math import gcd
from collections import Counter


def run():
    windows = (-8, 8, 24, 40)
    assert all(
        set(range(a, a + 8)).isdisjoint(range(b, b + 8)) for i, a in enumerate(windows) for b in windows[i + 1 :]
    )
    for p, q in product(range(2), repeat=2):
        child = 40 if p else 8
        first = 24 if p else -8
        both = child if q else first
        assert both == -8 + 32 * p + 16 * q
        assert (both == 24) == (p and not q)
    count = Counter()
    for base in (2054, 2055):
        for pm, qm in product(range(256), repeat=2):
            memory = {}
            for lane in range(8):
                p = (pm >> lane) & 1
                q = (qm >> lane) & 1
                g = base + 24 + lane
                s = base - 8 + lane
                child = base + (40 if p else 8) + lane
                first = g if p else s
                second = base + 8 + lane if q else g
                combined = child if q else first
                prefix = 4 * lane
                for addr, value in ((g, prefix + 1), (first, prefix + 3), (second, prefix), (combined, prefix + 2)):
                    memory[addr] = value
                assert (combined >> 3) - ((s) >> 3) == 4 * p + 2 * q
            assert [memory[base + 24 + i] for i in range(8)] == [
                4 * i + 2 * ((pm >> i) & 1) + ((qm >> i) & 1) for i in range(8)
            ]
            count[base] += 1
    assert gcd(16, 1 << 32) == 16 and (-2) % 16
    return count


if __name__ == "__main__":
    print(run())
