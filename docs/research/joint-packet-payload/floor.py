"""Combine the checked core startup and guarded STORE drain on one source."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from owner_service import analyze
from service import WEIGHT, prepare, read_model
from endpoint import max_credit
from startup_choices import launch_bounds


def derive(raw, target, budget, *, width=3, drain=3):
    """Exclude all makespans at most target if the middle service cannot fit."""
    if min(width, drain) < 1 or width + drain >= target:
        raise ValueError("startup and drain must be disjoint and leave an interior tick")
    _, _, _, _, _, tasks, _, dates = prepare(raw, target)
    costs = Counter()
    for engine, _, guard in tasks:
        if engine in WEIGHT and guard is not None:
            costs[guard] += WEIGHT[engine]
    # The startup optimizer charges these balanced cases and all mandatory
    # arithmetic. The remainder is bounded separately by eligible presence.
    extra = Counter()
    for (engine, _, guard), (first, last) in zip(tasks, dates, strict=True):
        if engine in WEIGHT and guard is not None and costs[guard] != costs[~guard] and first <= last and first < width:
            extra[guard] += WEIGHT[engine]
    ceiling = max_credit(extra, {max(g, ~g) for g in extra})
    startup = list(launch_bounds(raw, target, width, budget))
    late = analyze(raw, target, 0, drain, budget)
    head = min(60 * width, startup[-1]["upper"] + ceiling)
    required = late["middle_lower"] - head
    capacity = 60 * (target - width - drain)
    return dict(
        source_sha256=sha256(raw).hexdigest(),
        horizon=target,
        core_startup=startup,
        other_startup_credit=ceiling,
        other_startup_guards=len(extra),
        total_startup_credit=head,
        after_drain=late,
        middle_lower=required,
        middle_capacity=capacity,
        excludes_horizon=late["excludes"] or required > capacity,
    )


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("source", type=Path)
    args.add_argument("--target", type=int, required=True)
    args.add_argument("--budget", type=float, default=2)
    args.add_argument("--width", type=int, default=3)
    args.add_argument("--drain", type=int, default=3)
    p = args.parse_args()
    print(json.dumps(derive(read_model(p.source), p.target, p.budget, width=p.width, drain=p.drain), indent=2))
