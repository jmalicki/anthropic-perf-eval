"""Infer a word-affine field from the complete rows of a finite record table."""

from collections.abc import Iterable
from dataclasses import dataclass, replace

MODULUS = 1 << 32
MASK = MODULUS - 1


@dataclass(frozen=True)
class AffineField:
    scale: int
    offset: int

    def __call__(self, cursor: int) -> int:
        return (cursor * self.scale + self.offset) & MASK

    def emit(self, cursor, *, vector, constant):
        """Lower into the caller's SSA builder, sharing its ordinary constants."""
        if self.scale == 0:
            return constant(self.offset)
        if self.scale == 1:
            return vector("+", cursor, constant(self.offset)) if self.offset else cursor
        if self.offset == 0:
            return vector("*", cursor, constant(self.scale))
        return vector("multiply_add", cursor, constant(self.scale), constant(self.offset))


def affine_field(rows: Iterable[tuple[int, int]]) -> AffineField | None:
    """Return a valid formula for every supplied (address, field) pair, or None.

    Callers must supply every reachable row of the same table version. Subtract
    the first pair to eliminate the intercept. Each remaining equation restricts
    the multiplier modulo a power of two, so the strongest compatible residue
    satisfies their intersection, including duplicate and non-invertible strides.
    """
    pairs = iter(rows)
    first = next(pairs, None)
    if first is None:
        return None
    x0, y0 = first
    residue, period = 0, 1
    for x, y in pairs:
        dx, dy = (x - x0) & MASK, (y - y0) & MASK
        divisor = dx & -dx if dx else MODULUS
        if dy % divisor:
            return None
        modulus = MODULUS // divisor
        if modulus == 1:
            continue
        value = (dy // divisor) * pow(dx // divisor, -1, modulus) % modulus
        if (value - residue) % min(modulus, period):
            return None
        if modulus > period:
            residue, period = value, modulus
    return AffineField(residue, (y0 - residue * x0) & MASK)


@dataclass(frozen=True)
class ProjectedRecordRead:
    """Read a table field plus zero or more other fields using a vector of row cursors.

    The table producer (or input contract) supplies the complete field image at
    this program point. Every admitted row must support the declared physical
    read width. The additional fields retain their original offsets.
    """

    field: int
    payload: tuple[int, ...]
    # A scalar pair for every reachable row, in logical row order.
    rows: tuple[tuple[int, int], ...]
    expression: AffineField | None = None

    def recover(self, coordinates=None):
        """Substitute an affine SSA value for the field read when every row agrees.

        A separately computed coordinate, such as an ordinal, must correspond
        to the same logical row. Its SSA definition is charged by the caller.
        """
        values = (word for _, word in self.rows)
        coordinates = (addr for addr, _ in self.rows) if coordinates is None else coordinates
        expression = affine_field(zip(coordinates, values, strict=True))
        return replace(self, expression=expression) if expression is not None else None

    @property
    def loaded_offsets(self):
        return self.payload if self.expression is not None else (*self.payload, self.field)
