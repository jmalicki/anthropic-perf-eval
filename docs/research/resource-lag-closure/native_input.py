"""Identify the unpinned implementation choices in the archived native export."""

from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / "late-bit-affine-join" / "open.pb.gz"


def choices(model):
    return [
        tuple(r.exactly_one.literals)
        for r in model.constraints
        if r.HasField("exactly_one") and not r.enforcement_literal and r.name.startswith("alt_one_")
    ]


def assumptions(pairs, mask):
    selected = []
    for i, (a, b) in enumerate(pairs):
        selected.extend((b, ~a) if (mask >> i) & 1 else (a, ~b))
    return selected
