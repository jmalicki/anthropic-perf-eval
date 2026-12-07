"""Layouts for a parent table and its signed-digit children in one exclusive lease."""

from dataclasses import dataclass
from functools import lru_cache
from itertools import product


@dataclass(frozen=True)
class RecordRegion:
    rows: int
    stride: int
    band: int

    @property
    def origin(self):
        return 2 * self.band

    @property
    def steps(self):
        return (-self.band, self.band)

    def parent(self, ordinal):
        return self.origin + self.stride * ordinal

    def child(self, ordinal, high, low):
        """Both input digits are zero or one, in the consumer's selector convention."""
        return self.parent(ordinal) + self.steps[high] * (low - 2)


def place_relative_records(rows, parent_fields, child_fields, capacity, *, pack=8):
    """Reserve full write packs independently for each level and fit every full read.

    The signed-digit displacement selects four bands at ±one or ±two band
    widths relative to the middle parent band. Within each band, rows have
    the same stride, large enough for either payload. Round the band to a
    full STORE block so separate producers never overwrite each other's fields.
    """
    if any(type(x) is not int or x <= 0 for x in (rows, parent_fields, child_fields, capacity, pack)):
        raise ValueError("record dimensions must be positive integers")
    stride = max(parent_fields, child_fields)
    if stride > pack:
        raise ValueError("each record must fit one full-width read")
    band = (rows * stride + pack - 1) // pack * pack
    # The last child at the same ordinal as the last parent has the largest
    # physical read end. Both the last full write and read must fit the lease.
    if max(5 * band, 4 * band + (rows - 1) * stride + pack) > capacity:
        return None
    return RecordRegion(rows, stride, band)


@dataclass(frozen=True)
class SignedProductRegion:
    origin: int
    pitch: int
    parent_steps: tuple[int, int]
    child_steps: tuple[int, int]
    extent: int

    def parent(self, ordinal):
        digit = 3 - (ordinal & 3)
        return self.origin + self.pitch * (ordinal >> 2) + self.parent_steps[digit >> 1] * ((digit & 1) - 2)

    def child(self, ordinal, high, low):
        return self.parent(ordinal) + self.child_steps[high] * (low - 2)


@lru_cache(maxsize=32)
def place_signed_product_records(rows, parent_fields, child_fields, capacity, *, pack=8):
    """Choose among compact four-row tiles with separate parent and child STORE packs."""
    if any(type(x) is not int or x <= 0 for x in (rows, parent_fields, child_fields, capacity, pack)):
        raise ValueError("record dimensions must be positive integers")
    if rows % 4 or max(parent_fields, child_fields) > pack:
        raise ValueError("signed-product tiles need four parent rows and one vector per record")
    if rows * (parent_fields + 4 * child_fields) > capacity:
        return None
    limit = capacity // (rows // 4)
    choices = []
    width = max(parent_fields, child_fields)
    # Opposite signs are a compact four-start family. Try unequal magnitudes
    # for the parent so it can fit in different STORE blocks from its children.
    for a, b in product(range(width, 3 * width + 1), repeat=2):
        parent_steps = (-a, b)
        parents = tuple(step * digit for step in parent_steps for digit in (-2, -1))
        for child_step in range(child_fields, min(limit, 8 * width) + 1):
            child_steps = (-child_step, child_step)
            children = tuple(p + step * digit for p in parents for step in child_steps for digit in (-2, -1))
            left = min(*parents, *children)
            parent_words = {p + j for p in parents for j in range(parent_fields)}
            child_words = {p + j for p in children for j in range(child_fields)}
            if len(parent_words) != 4 * parent_fields or len(child_words) != 16 * child_fields:
                continue
            if parent_words & child_words:
                continue
            for lead in range(pack):
                origin = lead - left
                parent_packs = {(i + origin) // pack for i in parent_words}
                child_packs = {(i + origin) // pack for i in child_words}
                if parent_packs & child_packs:
                    continue
                pitch = (max(parent_packs | child_packs) + 1) * pack
                extent = max(pitch * (rows // 4), pitch * (rows // 4 - 1) + origin + max(*parents, *children) + pack)
                if extent <= capacity:
                    geometry = SignedProductRegion(origin, pitch, parent_steps, child_steps, extent)
                    choices.append(((extent, len(parent_packs | child_packs), a + b, child_step, origin), geometry))
    return min(choices, default=((), None), key=lambda choice: choice[0])[1]
