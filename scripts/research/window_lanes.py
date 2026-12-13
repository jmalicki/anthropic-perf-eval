"""Arithmetic lanes a physical tape issues in its steady-state window, against one cycle shorter.

An ALU slot is one arithmetic lane and a VALU slot is eight (``VLEN``). A cycle offers
``12 + 6 * 8 = 60`` lanes. For a tape of ``rows`` bundles this counts the lanes issued in the head
ticks ``[0, head)``, the window ``[head, rows - tail)`` and the tail, at the tape's own issue
clocks, and compares the window with ``(rows - 1 - head - tail) * 60``: the capacity of the
corresponding window one cycle shorter. The defaults (3, 2) are the arithmetic window of the
880-cycle price certificate (docs/research/881-constant-issue/target-880.json: lanes in [3, 878)
at horizon 880).

This is an **empirical indicator, not a bound**. The issue clocks are the tape's own; a retiming
can move work into the head and tail. On the 881 -> 880 chain (docs/research/packed-pooled-880),
pooled reallocation stayed at 881 on every measured tape whose excess was -4 or more, and reached
880 at -6 and -8, but one tape at -8 also stayed at 881. A bound is what
``retiming_price_certificate`` checks.

Usage: ``uv run python -m scripts.research.window_lanes TAPE [TAPE ...] [--head 3] [--tail 2]``
"""

from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path

from scripts.kernel_lift import CAP, VLEN

LANES_PER_CYCLE = CAP["alu"] + CAP["valu"] * VLEN


def bundle_lanes(bundle: dict) -> int:
    """Arithmetic lanes one bundle issues (debug slots and other engines count zero)."""
    return len(bundle.get("alu", ())) + VLEN * len(bundle.get("valu", ()))


def window_lanes(instrs: list[dict], *, head: int = 3, tail: int = 2) -> dict:
    """Head, window and tail lane counts of a tape, and the window excess one cycle shorter."""
    if type(head) is not int or type(tail) is not int or head < 0 or tail < 0:
        raise ValueError("head and tail must be non-negative integers")
    rows = len(instrs)
    if rows - 1 - head - tail <= 0:
        raise ValueError(f"a tape of {rows} bundles has no window with head {head} and tail {tail}")
    lanes = [bundle_lanes(bundle) for bundle in instrs]
    window = sum(lanes[head : rows - tail])
    capacity = (rows - 1 - head - tail) * LANES_PER_CYCLE
    return {
        "rows": rows,
        "head": head,
        "tail": tail,
        "lanes": sum(lanes),
        "head_lanes": sum(lanes[:head]),
        "window_lanes": window,
        "tail_lanes": sum(lanes[rows - tail :]),
        "shorter_window_capacity": capacity,
        "window_excess": window - capacity,
    }


def read_instrs(path: Path) -> list[dict]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt") as f:
        kernel = json.load(f)
    return kernel["instrs"] if isinstance(kernel, dict) else kernel


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("tapes", type=Path, nargs="+")
    parser.add_argument("--head", type=int, default=3)
    parser.add_argument("--tail", type=int, default=2)
    args = parser.parse_args()
    for path in args.tapes:
        try:
            row = window_lanes(read_instrs(path), head=args.head, tail=args.tail)
        except ValueError as error:
            parser.error(f"{path}: {error}")
        print(json.dumps({"tape": str(path), **row}), flush=True)


if __name__ == "__main__":
    main()
