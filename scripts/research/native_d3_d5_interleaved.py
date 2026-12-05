"""Stage an interleaved D3/D5 page using the original raw and pointer values."""

import argparse
import json
from pathlib import Path

from scripts.research import native_d5_one_anchor

# The consumer synthesizes -2+h directly from the low bit of each lazy hash.
# Expose the choice explicitly; a producer alone leaves the native address
# arithmetic untouched for the consumer to replace.
NEGATIVE_FOUR = None


def d3_start(row):
    reverse = 7 - row
    h0, h1, h2 = reverse >> 2, (reverse >> 1) & 1, reverse & 1
    return 7 + 64 + 4 * h0 + (24 if h1 else 16) * (2 - h2)


def d5_start(row):
    parent, child = divmod(row, 4)
    h3, h4 = (3 - child) >> 1, (3 - child) & 1
    return d3_start(parent) + (40 if h3 else -40) * (2 - h4)


LAYOUT = native_d5_one_anchor.Layout(
    tuple(map(d3_start, range(8))), tuple(map(d5_start, range(32))), (31, 71)
)


def build(archive):
    return native_d5_one_anchor.build(
        archive, layout=LAYOUT, install_address_routes=False
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.archive)[-1], indent=2))


if __name__ == "__main__":
    main()
