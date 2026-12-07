"""Price ideal shallow lookups and downstream address producers on a banked tape."""

import argparse
from collections import Counter
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path

from discover import Index
from grant_frontier import address_groups, minimum_grants
from packed_forwarding import Physical, discover, live_slice, lookup_ports
from packed_placement import Layout, WIDTH, recorded_shape, require
from problem import SLOT_LIMITS


def measure(source, tape, target, budget, visits):
    shape = recorded_shape(source)
    require(shape is not None, "full native SSA required")
    layouts = [discover(source, Layout.from_params(*shape, upstream=flag)) for flag in (False, True)]
    records = layouts[0]["records"]
    require(records and records == layouts[1]["records"], "the two headers have different lookup bindings")
    require(all(r["known_abi_calendar_checked"] for r in records), "source calendar does not establish table ownership")
    physical = Physical(source, tape)
    index = Index(source)
    by_visit = {v: address_groups(index, physical, v) for v in visits}
    active = [v for v, groups in by_visit.items() if groups]
    capacity = SLOT_LIMITS["alu"] + WIDTH * SLOT_LIMITS["valu"]
    _, root_mix, lookup, inputs = lookup_ports(physical, records)
    # Each grant includes only the producer instruction. Reachability then
    # accounts for every shared ancestor still needed by stores or input ports.
    scopes = []
    for shallow in (False, True):
        free = lookup | root_mix if shallow else set()
        roots = inputs if shallow else set()
        for size in range(len(active) + 1):
            for chosen in combinations(active, size):
                grants = free.union(*(g for v in chosen for g in by_visit[v].values()))
                counts = Counter(ref[1] for ref in live_slice(physical, grants, roots))
                lanes = counts["alu"] + WIDTH * counts["valu"]
                scopes.append(
                    dict(
                        free_shallow=shallow,
                        free_address_rounds=chosen,
                        lanes=lanes,
                        floor=(lanes + capacity - 1) // capacity,
                        replacement_lane_budget=target * capacity - lanes,
                        live_issues=dict(sorted(counts.items())),
                    )
                )
    frontiers = []
    for v in active:
        others = [k for k in active if k != v]
        free = (lookup | root_mix).union(*(g for k in others for g in by_visit[k].values()))
        row = minimum_grants(physical, source, free, inputs, v, target * capacity, budget)
        frontiers.append(
            dict(
                other_free_rounds=others,
                round=v,
                status=row["status"],
                minimum_groups=row["minimum_groups"],
                witness=row["witness"],
                remaining_lanes=row["witness_remaining_work"],
                deterministic_time=row["deterministic"],
            )
        )
    return dict(
        target=target,
        arithmetic_lanes_per_tick=capacity,
        solver_budget=budget,
        discovered_by_round=dict(sorted(Counter(r["annotation"]["round"] for r in records).items())),
        address_groups_by_round={k: len(v) for k, v in by_visit.items()},
        memory=[
            {
                k: r[k]
                for k in (
                    "header_pointers",
                    "fixed_store_word_events",
                    "disjoint_conditional_store_word_events",
                    "rejected",
                )
                if k in r
            }
            for r in layouts
        ],
        scopes=scopes,
        frontiers=frontiers,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssa", type=Path)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--target", type=int, default=860)
    parser.add_argument("--budget", type=float, default=2)
    parser.add_argument("--address-rounds", type=int, nargs="+", default=[5, 7, 9])
    args = parser.parse_args()
    if args.target <= 0 or args.budget <= 0:
        parser.error("target and deterministic budget must be positive")
    raw, kernel = args.ssa.read_bytes(), args.kernel.read_bytes()
    result = measure(
        json.loads(raw), json.loads(kernel)["instrs"], args.target, args.budget, sorted(set(args.address_rounds))
    )
    print(
        json.dumps(
            dict(ssa_sha256=sha256(raw).hexdigest(), kernel_sha256=sha256(kernel).hexdigest(), **result), indent=2
        )
    )


if __name__ == "__main__":
    main()
