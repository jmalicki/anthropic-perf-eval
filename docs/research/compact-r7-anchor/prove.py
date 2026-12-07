"""Normalize a fully covered numeric pointer field before checking each reference round."""

import argparse
from hashlib import sha256
import json
from math import gcd
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "compact-child-record"))
from induction import verify
from verification.ssa_equivalence import _TemporalMemory


class NumericFields(_TemporalMemory):
    def load(self, address):
        words = self.possible.get(address)
        if words is not None and len(words) >= 2 and words.issubset(self.words):
            reads = sorted((w, self.terms.const_value(self.words[w])) for w in words)
            if all(value is not None for _, value in reads):
                base, value = reads[0]
                word, other = min(reads[1:], key=lambda p: gcd(p[0] - base, 1 << 32))
                factor = gcd(word - base, 1 << 32)
                if (other - value) % factor == 0:
                    modulus = (1 << 32) // factor
                    scale = (other - value) // factor * pow((word - base) // factor, -1, modulus) % modulus
                    bias = (value - scale * base) % (1 << 32)
                    if all((scale * w + bias) % (1 << 32) == v for w, v in reads):
                        return self.terms.linear(bias, [(address, scale)])
        return super().load(address)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("schedule", type=Path)
    raw = parser.parse_args().schedule.read_bytes()
    print(
        json.dumps(
            {
                "ssa_sha256": sha256(raw).hexdigest(),
                "checks": [
                    verify(json.loads(raw), upstream=u, compact=False, memory_type=NumericFields) for u in (False, True)
                ],
            },
            indent=2,
        )
    )
