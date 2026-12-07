"""Check integer engine-window deficits in the fixed-original-clock neighborhoods."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

import numpy as np

from repair import CAPACITY, HORIZON, NATIVE, build, enabled, read_model, task_list


def census(raw, fixture, suffix):
    source, model, meta = build(raw, fixture, False, suffix)
    active = defaultdict(list)
    for engine, clock, literal in task_list(source):
        if literal is not None:
            idx = max(literal, ~literal)
            domain = model.variables[idx].domain
            if len(domain) != 2 or domain[0] != domain[1]:
                raise ValueError("expected exact original issue activity")
            if domain[0] != int(literal >= 0):
                continue
        domain = model.variables[clock].domain
        first, last = domain[0], min(domain[-1], HORIZON - 1)
        if first > last:
            raise ValueError("active issue has no date")
        active[engine].append((first, last, clock))
    deficits = {}
    for engine, issues in active.items():
        matrix = np.zeros((HORIZON, HORIZON), dtype=np.int32)
        for lo, hi, _ in issues:
            matrix[lo, hi] += 1
        contained = matrix[::-1].cumsum(axis=0)[::-1].cumsum(axis=1)
        ticks = np.arange(HORIZON)
        slack = CAPACITY[engine] * (ticks[None, :] - ticks[:, None] + 1) - contained
        slack[ticks[:, None] > ticks[None, :]] = np.iinfo(np.int32).max
        first, last = (int(i) for i in np.unravel_index(slack.argmin(), slack.shape))
        if slack[first, last] < 0:
            deficits[engine] = {
                "window": [first, last + 1],
                "slots": CAPACITY[engine] * (last - first + 1),
                "issues": [
                    [source.variables[clock].name, lo, hi] for lo, hi, clock in issues if lo >= first and hi <= last
                ],
            }
    return {
        "suffix": suffix,
        "source_sha256": meta["source_sha256"],
        "fixed_actual_suffix_clocks": meta["fixed_actual_suffix_clocks"],
        "deficits": deficits,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--fixture", type=Path, default=NATIVE / "vector-startup-w7-alu16-early-fixture.json")
    parser.add_argument("--suffixes", type=int, nargs="+", default=[7, 8, 24])
    args = parser.parse_args()
    raw = read_model(args.source)
    fixture = json.loads(args.fixture.read_text())
    print(json.dumps([census(raw, fixture, n) for n in args.suffixes], indent=2))


if __name__ == "__main__":
    main()
