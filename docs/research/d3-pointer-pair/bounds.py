"""Check the physical record bound and a relaxed complete-machine port tradeoff."""

import argparse
from collections import Counter, defaultdict
from itertools import combinations, permutations
import json
from pathlib import Path
import random

from ortools.sat.python import cp_model

import problem
from upstream.tests import frozen_problem


def distinct_field_signatures():
    for model in (frozen_problem, problem):
        signatures = defaultdict(list)
        for seed in range(32):
            random.seed(seed)
            tree = model.Tree.generate(10)
            inputs = model.Input.generate(tree, 256, 16)
            indices_base = model.build_mem_image(tree, inputs)[5]
            inputs.rounds = 3
            model.reference_kernel(tree, inputs)
            for i, p in enumerate(inputs.indices):
                for h, q in enumerate((2 * p + 1, 2 * p + 2)):
                    signatures[i // 8, i % 8, 0, h].append(tree.values[q] ^ 0xB55A4F09)
                    signatures[i // 8, i % 8, 1, h].append(indices_base + 24 + 3 * (2 * q + 1 - 31))
        for g in range(32):
            fields = [tuple(values) for (group, *_), values in signatures.items() if group == g]
            assert len(fields) == len(set(fields)) == 32


def record_orders():
    matched = 0
    for c0, c1, p0, p1 in permutations(range(8), 4):
        least_spacing = max(c0, c1, p0, p1) - min(c0, c1, p0, p1) + 1
        assert least_spacing >= 4
        if c1 - c0 != p1 - p0:
            continue
        matched += 1
        displacement = abs(p0 - c0)
        assert least_spacing > displacement
        for m in range(1, 9):
            # m consecutive bases a, a+d, ..., a+(m-1)d can carry
            # at most m+1 source records, even with every predicate shift.
            assert (m + 1) * least_spacing > (m - 1) * displacement + 7
    return matched


def group_costs(ssa):
    costs = Counter()
    for group in range(32):
        group_ops = [
            op
            for op in ssa["ssa_ops"]
            if op.get("source_info", {}).get("round") == 5
            and op["source_info"]["group"] == group
            and op["source_info"]["phase"] == "tree_access"
        ]
        counts = Counter(op["opcode"] for op in group_ops)
        assert counts["vload"] == 8
        costs[counts["multiply_add"] - 1, counts["vselect"]] += 1
    return costs


def relaxed(ports, costs, horizon, flow_width):
    model = cp_model.CpModel()
    load = []
    flow = []
    profits = []
    for (fmas, old_flow), limit in costs.items():
        n = model.new_int_var(0, limit, "groups")
        extra = model.new_int_var(0, 8 * limit, "extra_loads")
        arithmetic = model.new_int_var(0, 16 * limit, "arithmetic_words")
        transfer = model.new_int_var(0, 16 * limit, "flow_issues")
        model.add(extra <= 8 * n)
        model.add(arithmetic + flow_width * transfer + 2 * extra >= 16 * n)
        load.append(extra)
        flow.append(transfer - old_flow * n)
        profits.append(8 * fmas * n - arithmetic)
    model.add(sum(load) + ports["load"] <= 2 * horizon)
    model.add(sum(flow) + ports["flow"] <= horizon)
    model.maximize(sum(profits))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = 1
    status = solver.solve(model)
    assert status == cp_model.OPTIMAL
    return dict(
        horizon=horizon,
        flow_words=flow_width,
        upper_bound=solver.value(sum(profits)),
        deterministic_time=solver.response_proto.deterministic_time,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("native_schedule", type=Path)
    args = parser.parse_args()
    distinct_field_signatures()
    same_delta = record_orders()
    ports = Counter(e for b in json.loads(args.tape.read_text())["instrs"] for e, ss in b.items() for _ in ss)
    costs = group_costs(json.loads(args.native_schedule.read_text()))
    print(
        json.dumps(
            {
                "distinct_field_pairs_per_group": len(list(combinations(range(32), 2))),
                "field_orders": 1680,
                "matching_branch_delta_orders": same_delta,
                "source_ports": ports,
                "source_D5_groups": [[fmas, flows, n] for (fmas, flows), n in sorted(costs.items())],
                "relaxed": [
                    relaxed(ports, costs, horizon, width) for horizon in (859, 861, 880, 881) for width in (1, 8)
                ],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
