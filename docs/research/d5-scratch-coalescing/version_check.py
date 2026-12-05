"""Replay decoded local layouts with pre-bundle reads and simultaneous writes."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

from source import check


def verify(result):
    if result["status"] not in ("OPTIMAL", "FEASIBLE"):
        return False
    config = result["config"]
    width = config["width"]
    fields = config["pointers"]
    reads, writes = defaultdict(list), defaultdict(dict)
    bases, offsets = result["bases"], result["offsets"]

    def put(t, address, value):
        check(address not in writes[t], "simultaneous writes alias")
        writes[t][address] = value

    for lane, tick in enumerate(result["loads"]):
        base = bases[f"packet_{lane}"]
        for field, offset in enumerate(offsets):
            put(tick, base + offset, (lane, field))
        root = result["roots"][lane]
        reads[root].append((base + offsets[2], (lane, 2)))
    for side, tick in enumerate(result["selects"]):
        demanded = range(width) if config["full_select"] else range(side, width, 2)
        for lane in demanded:
            for f in (0, 1):
                reads[tick].append((bases[f"child_{side}_arm_{f}"] + lane, (lane, f)))
        for lane in range(width):
            put(tick, bases[f"child_{side}_out"] + lane, ("child", side, lane))
    pairs = [(0,)] if fields == 1 else [(0, 2), (1, 3)] if fields == 4 else [(0, 1)] if fields else []
    pointer_readers = {int(k): t for k, t in result["pointer_readers"].items()}
    for j, pair in enumerate(pairs):
        dates = {pointer_readers[f] for f in pair}
        check(len(dates) == 1, "split pointer operand reads")
        (tick,) = dates
        for lane in range(width):
            for f in pair:
                reads[tick].append((bases[f"pointer_{f}"] + lane, (lane, f + 3)))
            put(tick, bases[f"pointer_reader_{j}_out"] + lane, ("pointer", j, lane))

    for lane, field, tick in result["copy_sites"]:
        side = 0 if config["full_select"] else lane % 2
        source = bases[f"packet_{lane}"] + offsets[field]
        target = bases[f"child_{side}_arm_{field}"] if field < 2 else bases[f"pointer_{field - 3}"]
        reads[tick].append((source, (lane, field)))
        put(tick, target + lane, (lane, field))
    scratch = {}
    for tick in sorted(reads.keys() | writes.keys()):
        for address, want in reads[tick]:
            check(scratch.get(address) == want, f"wrong reaching value at {address} before bundle {tick}")
        scratch.update(writes[tick])
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path)
    args = parser.parse_args()
    print(sum(verify(json.loads(line)) for line in args.receipt.read_text().splitlines()))
