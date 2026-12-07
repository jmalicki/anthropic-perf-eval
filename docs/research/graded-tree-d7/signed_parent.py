"""Place signed-product parents in unused lanes of quantized child table blocks."""

from dataclasses import dataclass
from itertools import product


@dataclass(frozen=True)
class SignedParent:
    bias: int
    steps: tuple[int, int]
    pitch: int

    def row(self, rank):
        # The low half has b0=1. Reversed low bits follow traversal order.
        b1, b2 = 1 - (rank // 2 % 2), 1 - (rank % 2)
        return self.bias + (rank // 4) * 4 * self.pitch + self.steps[b1] * (b2 - 2)


def layouts(pitch=32, capacity=256, width=8, parent_fields=3, child_fields=3):
    """Enumerate the signed-product layout family with equal translated halves."""
    if pitch <= 0 or pitch & (pitch - 1) or width <= 0 or pitch % width:
        raise ValueError("need a power-of-two parent pitch divisible by the child stride")
    if not 0 < parent_fields <= width or not 0 < child_fields <= width:
        raise ValueError("invalid live field widths")
    candidates = []
    for rank in (3, 2, 1, 0):
        candidates.append(
            [
                x
                for x in range(capacity - 4 * pitch - width + 1)
                if child_fields <= x % width <= width - parent_fields
                and all((offset + x) // pitch == rank for offset in (6, 7))
            ]
        )
    for x00, x01, x10, x11 in product(*candidates):
        if 2 * x01 - x00 == 2 * x11 - x10:
            yield SignedParent(2 * x01 - x00, (x01 - x00, x11 - x10), pitch)


def selected():
    # Prefer shared existing factors and contiguous stage lanes.
    return min(
        layouts(),
        key=lambda x: (
            -sum(s in (-8, -16, -32, -64) for s in x.steps),
            len({x.row(r) % 8 for r in range(8)}),
            x.bias,
            x.steps,
        ),
    )


def tagged_layouts():
    """Absolute 16-word parent pages with bit 2 clear, above the larger header's Tree."""
    choices = [[x for x in range(7, 64) if x // 16 == r and not x & 4] for r in (3, 2, 1, 0)]
    for a, b, c, d in product(*choices):
        if 2 * b - a == 2 * d - c:
            yield SignedParent(2 * b - a, (b - a, d - c), 16)


def tagged_child(rank, b3, b4):
    return 143 + 16 * rank - 8 * b3 - 4 * b4
