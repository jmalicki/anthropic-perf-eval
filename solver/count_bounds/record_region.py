"""A linear parent table with four signed-digit child bands in one exclusive lease."""

from dataclasses import dataclass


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
