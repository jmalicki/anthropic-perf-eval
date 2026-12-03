"""Generate deterministic resource-schedule cases with independently known optima."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import random

from ortools.sat.python import cp_model


def make_case(cycles, gaps, capacities):
    """Plant a feasible schedule that fills each issue resource in every cycle.

    A seeded draw assigns each operation one predecessor in the previous layer.
    The optimum is the issue-capacity floor; inserting gaps supplies a worse
    complete hint without changing the feasible graph.
    """
    model = cp_model.CpModel()
    random_order = random.Random(0)
    width = sum(capacities)
    operators = [model.new_int_var(0, 2 * cycles, f"c{i}") for i in range(cycles * width)]
    intervals = [model.new_fixed_size_interval_var(c, 1, f"interval{i}") for i, c in enumerate(operators)]
    makespan = model.new_int_var(1, 2 * cycles, "makespan")
    model.minimize(makespan)
    offset = 0
    for capacity in capacities:
        subset = [intervals[t * width + i] for t in range(cycles) for i in range(offset, offset + capacity)]
        model.add_cumulative(subset, [1] * len(subset), capacity)
        offset += capacity
    for t in range(cycles):
        for i, current in enumerate(operators[t * width : (t + 1) * width]):
            model.add(current + 1 <= makespan)
            if t:
                pred = (t - 1) * width + ((i + random_order.randrange(width)) % width)
                model.add(operators[pred] < current).with_name(f"prec_raw_{t * width + i}_{pred}")
            # The unmodified compact witness starts every layer at t. The
            # hint inserts gaps without violating a precedence or issue limit.
            model.add_hint(current, t + sum(gap <= t for gap in gaps))
    model.add_hint(makespan, cycles + len(gaps))
    optimum_witness = [i // width for i in range(len(operators))] + [cycles]
    return model, optimum_witness


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    cases = [
        ("small", 28, (12,), (2, 3, 1)),
        ("medium", 64, (17, 34), (4, 3, 1)),
        ("large", 128, (19, 51, 90), (6, 12, 2, 1)),
    ]
    manifest = {}
    for name, optimum, gaps, capacities in cases:
        model, assignment = make_case(optimum, gaps, capacities)
        if not model.export_to_file(str(args.out / f"{name}.pb")):
            raise RuntimeError(f"failed to export {name}")
        manifest[name] = {
            "optimum": optimum,
            "original_hint": optimum + len(gaps),
            "capacities": capacities,
            "gaps": gaps,
            "optimum_witness": assignment,
        }
    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main()
