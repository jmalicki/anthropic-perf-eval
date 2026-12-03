"""Price scratch base placement with fixed packet, copy and consumer clocks."""

import argparse
import itertools
import json
from collections import defaultdict
from pathlib import Path

from output import write_new

from ortools.sat.python import cp_model


def live_words(ssa):
    """Represent each word with its closed lifetime and original packet identity."""
    ops = ssa["ssa_ops"]
    lanes = {int(v): words for v, words in ssa["vector_group_lanes"].items()}
    parts = {w: (v, i) for v, words in lanes.items() for i, w in enumerate(words)}
    defs = {int(o["dest"][1:].split("_")[0]): o for o in ops if o.get("dest")}
    readers = defaultdict(list)
    for op in ops:
        if op["cycle"] >= 0:
            for arg in op["srcs"]:
                if "VReg" in arg:
                    readers[arg["VReg"]["id"]].append(op)
    groups = defaultdict(dict)
    candidates = defaultdict(list)
    for dst, copy in defs.items():
        meta = copy.get("source_info") or {}
        if (meta.get("round"), meta.get("phase"), copy["opcode"]) != (13, "tree_access", "+"):
            continue
        value, zero = [a["VReg"]["id"] for a in copy["srcs"]]
        packet, field = parts[value]
        vector, lane = parts[dst]
        (consumer,) = readers[vector]
        if zero != 0 or defs[packet]["opcode"] != "vload" or consumer["opcode"] != "select_choice":
            raise ValueError("unexpected packet transpose site")
        group = meta["group"]
        words = groups[group]
        start = 2 * defs[packet]["cycle"] + 1
        for j, word in enumerate(lanes[packet]):
            last = max([start, *(2 * op["cycle"] for op in readers[word])])
            words["p", lane, j] = (start, last, (lane, j))
        words["a", field, lane] = (2 * copy["cycle"] + 1, 2 * consumer["cycle"], (lane, field))
        candidates[group].append((lane, field))
    return groups, candidates


def solve_group(words, sites, budget):
    labels = list(dict.fromkeys((kind, group) for kind, group, _ in words))
    limit = 8 * len(labels) - 8
    model = cp_model.CpModel()
    bases = {k: model.new_int_var(0, limit, str(k)) for k in labels}
    forbidden = defaultdict(set)
    for ((k, i, j), (s1, e1, id1)), ((t, h, n), (s2, e2, id2)) in itertools.combinations(words.items(), 2):
        if (k, i) == (t, h) or e1 < s2 or e2 < s1 or id1 == id2:
            continue
        left, right = (k, i), (t, h)
        if left < right:
            forbidden[left, right].add(n - j)
        else:
            forbidden[right, left].add(j - n)
    for (left, right), banned in forbidden.items():
        allowed = sorted(set(range(-limit, limit + 1)) - banned)
        model.add_linear_expression_in_domain(bases[left] - bases[right], cp_model.Domain.from_values(allowed))
    copies = []
    for lane, field in sites:
        left, right = ("p", lane), ("a", field)
        if field - lane in forbidden[right, left]:
            continue
        choose = model.new_bool_var(f"copy-{lane}-{field}")
        model.add(bases[left] + field == bases[right] + lane).only_enforce_if(choose)
        copies.append((lane, field, choose))
    model.maximize(sum(choice for _, _, choice in copies))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    result = {
        "status": solver.status_name(status),
        "bound": solver.best_objective_bound,
        "dtime": solver.response_proto.deterministic_time,
    }
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        result.update(
            opt=int(solver.objective_value),
            bases={str(k): solver.value(b) for k, b in bases.items()},
            selected=[(i, f) for i, f, choose in copies if solver.value(choose)],
        )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssa", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--deterministic-time-per-group", type=float, default=0.15)
    args = parser.parse_args()
    groups, candidates = live_words(json.loads(args.ssa.read_text()))
    if len(groups) != 32 or any(len(row) != 48 for row in candidates.values()):
        raise ValueError("expected the full terminal ancestor placement")
    result = {
        g: solve_group(words, candidates[g], args.deterministic_time_per_group) for g, words in sorted(groups.items())
    }
    write_new(args.output, json.dumps(result, indent=2).encode())
    print(
        "incumbent",
        sum(row.get("opt", 0) for row in result.values()),
        "upper bound",
        sum(row["bound"] for row in result.values()),
    )


if __name__ == "__main__":
    main()
