"""Exact count relaxation for interchangeable group-local layouts on one fixed stream."""

from collections import Counter
from dataclasses import dataclass
import argparse
import json
from pathlib import Path


@dataclass(frozen=True)
class Counts:
    arithmetic_lanes: int
    load: int
    store: int
    flow: int


def count(tape, width):
    slots = Counter()
    for index, bundle in enumerate(tape):
        for slot in bundle.get("flow", ()):
            if slot[0] not in ("vselect", "select", "add_imm", "pause") and not (
                slot[0] == "halt" and index == len(tape) - 1
            ):
                raise ValueError("static count requires a straight-line executed stream")
        slots.update({engine: len(ops) for engine, ops in bundle.items()})
    return Counts(slots["alu"] + width * slots["valu"], slots["load"], slots["store"], slots["flow"])


def projection(work, capacity, groups, width, horizon):
    """Each group removes width arithmetic lanes using +1 FLOW or +1 LOAD/+width STORE.

    The dual transpose's +2 LOAD/+2*width STORE is dominated for these free
    interchangeable sites. A returned count assignment settles the relaxed model.
    """
    if (
        min(vars(work).values()) < 0
        or min(groups, horizon) < 0
        or width < 1
        or min(vars(capacity).values()) < 1
    ):
        raise ValueError("invalid issue model")
    free = {k: horizon * getattr(capacity, k) - v for k, v in vars(work).items()}
    blocked = [k for k in ("flow", "load", "store") if free[k] < 0]
    if blocked:
        return {
            "hypothetical_cycle_limit": horizon,
            "overfull_fixed_ports": blocked,
            "maximum_groups_under_port_budgets": None,
            "arithmetic_lanes_still_over_capacity": None,
            "feasible": False,
        }
    half = min(groups, free["flow"])
    single = min(groups - half, free["load"], free["store"] // width)
    excess = -free["arithmetic_lanes"] - width * (half + single)
    return {
        "hypothetical_cycle_limit": horizon,
        "half_select_groups": half,
        "single_arm_groups": single,
        "maximum_groups_under_port_budgets": half + single,
        "arithmetic_lanes_still_over_capacity": max(0, excess),
        "unused_arithmetic_lanes": max(0, -excess),
        "feasible": excess <= 0,
    }


def floor(work, capacity, groups, width):
    lo = -1
    hi = max((v + getattr(capacity, k) - 1) // getattr(capacity, k) for k, v in vars(work).items())
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if projection(work, capacity, groups, width, mid)["feasible"]:
            hi = mid
        else:
            lo = mid
    return hi


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--groups", type=int, required=True, help="caller-verified eligible site count")
    parser.add_argument("--limits", type=int, nargs="+", default=[880, 860, 850])
    parser.add_argument("--width", type=int, default=8)
    parser.add_argument(
        "--capacities",
        nargs=4,
        type=int,
        default=[60, 2, 2, 1],
        metavar=("ARITHMETIC_LANES", "LOAD", "STORE", "FLOW"),
    )
    args = parser.parse_args()
    work = count(json.loads(args.kernel.read_text())["instrs"], args.width)
    capacity = Counts(*args.capacities)
    f = floor(work, capacity, args.groups, args.width)
    print(
        json.dumps(
            {
                "fixed_work": vars(work),
                "aggregate_relaxation_floor": f,
                "rows": [
                    projection(work, capacity, args.groups, args.width, h)
                    for h in sorted(set([max(0, f - 1), f] + args.limits))
                ],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
