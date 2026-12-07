"""Price the existing setup that exclusively feeds selected address rounds on a straight-line tape."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from scripts.lane_role_attribution import classify, run
from scripts.research.public_batch_slice import conservative_graph
from upstream.tests.frozen_problem import VLEN


def exclusive_consumers(users, address_ops, setup_ops):
    """Price each setup only if every use reaches a replaceable address before any other consumer."""
    owners = {}
    for index in reversed(sorted(address_ops | setup_ops)):
        if index in address_ops:
            owners[index] = frozenset([index])
        else:
            consumers = users.get(index, ())
            if consumers and all(reader in owners for reader in consumers):
                owners[index] = frozenset().union(*(owners[reader] for reader in consumers))
    return owners


def address_owners(program, seed):
    """Map each eligible physical issue to every address round that must retire to free it."""
    for bundle in program:
        if set(bundle) - {"alu", "valu", "flow", "load", "store"}:
            raise ValueError("expected a straight-line arithmetic and memory tape")
        if any(slot[0] not in {"select", "vselect", "add_imm"} for slot in bundle.get("flow", ())):
            raise ValueError("expected a straight-line tape without control transfers")
    machine, layout, values = run(program, seed)
    roles, _ = classify(machine, layout, values)
    labels = defaultdict(list)
    for node, (role, round_id, *_rest) in roles.items():
        pc, engine, slot = machine.g.info[node][:3]
        labels[pc, engine, slot].append((role, round_id))

    graph = conservative_graph(program)
    users = defaultdict(list)
    for writer, reader in graph.raw:
        users[writer].append(reader)
    next_slot = Counter()
    issues = []
    for op in graph.ops:
        key = op.cycle, op.engine
        issue = (*key, next_slot[key])
        next_slot[key] += 1
        if program[op.cycle][op.engine][issue[2]] != op.slot:
            raise ValueError("physical slot and lifted instruction disagree")
        issues.append(issue)

    address_rounds = {}
    setup_ops = set()
    for op, issue in zip(graph.ops, issues, strict=True):
        tags = labels[issue]
        if op.engine in {"alu", "valu"}:
            if len(tags) != (VLEN if op.engine == "valu" else 1):
                raise ValueError("incomplete arithmetic lane classification")
            if len(set(tags)) == 1 and tags[0][0] == "index/address" and tags[0][1] is not None:
                address_rounds[op.index] = tags[0][1]
            elif all(role in {"broadcast", "constant/setup"} for role, _ in tags):
                setup_ops.add(op.index)
        elif op.engine == "flow" or (op.engine == "load" and op.slot[0] == "const"):
            setup_ops.add(op.index)

    owners = exclusive_consumers(users, set(address_rounds), setup_ops)
    rows = []
    for index, required in sorted(owners.items()):
        op = graph.ops[index]
        rows.append(
            {
                "issue": issues[index],
                "kind": "address" if index in address_rounds else "setup",
                "opcode": op.slot[0],
                "rounds": sorted({address_rounds[user] for user in required}),
                "requires": [issues[user] for user in sorted(required)],
            }
        )
    return rows


def price_setup(rows, rounds, limit, budget):
    """Maximize arithmetic setup credit when at most limit existing address issues are replaced."""
    from ortools.sat.python import cp_model

    members = defaultdict(set)
    weights = {}
    for i, row in enumerate(rows):
        engine = row["issue"][1]
        if row["kind"] != "setup" or engine not in {"alu", "valu"} or not set(row["rounds"]) <= rounds:
            continue
        weights[i] = VLEN if engine == "valu" else 1
        for address in row["requires"]:
            members[tuple(address)].add(i)
    groups = Counter(frozenset(required) for required in members.values())
    model = cp_model.CpModel()
    selected = {group: model.new_bool_var(f"group_{i}") for i, group in enumerate(groups)}
    model.add(sum(size * selected[group] for group, size in groups.items()) <= limit)
    credits = []
    for i, weight in weights.items():
        paid = model.new_bool_var(f"setup_{i}")
        for group, choice in selected.items():
            if i in group:
                model.add(paid <= choice)
        credits.append(paid * weight)
    model.maximize(sum(credits))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 1
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    feasible = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    chosen = {group for group, var in selected.items() if feasible and solver.value(var)}
    return {
        "limit": limit,
        "groups": len(groups),
        "status": solver.status_name(status),
        "setup_lanes": int(solver.objective_value) if feasible else None,
        "upper_bound": solver.best_objective_bound if feasible else None,
        "deterministic_time": solver.response_proto.deterministic_time,
        "selected": sorted(address for address, required in members.items() if frozenset(required) in chosen),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--seed", type=int, default=123)
    parser.add_argument("--issues", action="store_true", help="emit individual (cycle, engine, slot) consumers")
    parser.add_argument("--limits", type=int, nargs="+", help="price setup at each address-issue limit")
    parser.add_argument("--rounds", type=int, nargs="+", help="restrict pricing to these address rounds")
    parser.add_argument("--dtime", type=float, default=1.0, help="deterministic budget per pricing solve")
    args = parser.parse_args()
    if args.limits and (min(args.limits) < 0 or not args.rounds or args.dtime <= 0 or args.issues):
        parser.error("--limits needs nonnegative limits, --rounds, positive --dtime, and summary output")
    if args.rounds and not args.limits:
        parser.error("--rounds requires --limits")
    tape = json.loads(args.kernel.read_text())
    if (tape["forest_height"], tape["batch_size"], tape["rounds"]) != (10, 256, 16):
        parser.error("lane attribution requires height 10, batch 256 and 16 rounds")
    rows = address_owners(tape["instrs"], args.seed)
    if args.limits:
        results = [price_setup(rows, set(args.rounds), limit, args.dtime) for limit in args.limits]
        print(json.dumps(results, indent=2))
    elif args.issues:
        print(json.dumps(rows, indent=2))
    else:
        counts = Counter((r["kind"], tuple(r["rounds"]), r["issue"][1], r["opcode"]) for r in rows)
        print(
            json.dumps(
                [
                    dict(kind=kind, rounds=rounds, engine=engine, opcode=opcode, slots=count)
                    for (kind, rounds, engine, opcode), count in sorted(counts.items())
                ],
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
