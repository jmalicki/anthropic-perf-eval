"""Attribute physical packing choices to the ordinary compiler's SSA owners."""

import argparse
from collections import Counter, defaultdict
from pathlib import Path
import json

from scripts.inspect_schedule import Schedule, slot_ints
from scripts.kernel_lift import Graph, condense, scratch_edges
from scripts.research.constant_issue_repair import checked_ops, instruction_digest, read_json
from scripts.research.retiming_revectorization import reaching_octets


def excluded_by_precedence(graph, groups):
    # Propagate bits for "reachable" and "reachable with positive delay". A
    # common clock is impossible if a member must precede another by a tick.
    components = condense(graph)
    flags = {i: 1 << j for j, i in enumerate(sorted({i for g in groups for i in g}))}
    weak = [0] * len(components.members)
    strict = weak.copy()
    for component in components.order:
        for i in components.members[component]:
            weak[component] |= flags.get(i, 0)
        for parent, lag in components.preds[component]:
            strict[component] |= weak[parent] if lag > 0 else strict[parent]
            weak[component] |= weak[parent]
    excluded = set()
    for group in groups:
        mask = sum(flags[i] for i in group)
        if any(strict[components.group[i]] & mask for i in group):
            excluded.add(group)
    return excluded


def audit(tape, raw):
    code = tape if isinstance(tape, list) else tape["instrs"]
    ops = checked_ops(dict(instrs=code))
    sched = Schedule(raw, code)
    index = defaultdict(list)
    for low in raw["ops"]:
        key = (low["cycle"], low["engine"], tuple(slot_ints(low["slot"])))
        index[key].append(sched._owner_of(low))
    owners = []
    for op in ops:
        rows = index[op.cycle, op.engine, tuple(op.slot)]
        if len(rows) != 1 or rows[0][0] is None:
            raise ValueError("ambiguous SSA owner for physical instruction")
        owners.append(rows[0])
    groups = reaching_octets(ops)
    edges, raw_deps = scratch_edges(ops)
    fixed = excluded_by_precedence(Graph(ops, edges, 0, raw_deps, {}), groups)
    true = excluded_by_precedence(Graph(ops, {pair: 1 for pair in raw_deps}, 0, raw_deps, {}), groups)
    counts = defaultdict(Counter)
    for group in groups:
        ids = {owners[i][0] for i in group}
        shifted = len(ids) == 1 and all(owners[i][1].startswith("lane ") for i in group)
        family = "native_vector_previously_split" if shifted else "other_native_owners"
        row = counts[family]
        row["groups"] += 1
        row["cross_tick"] += len({ops[i].cycle for i in group}) > 1
        row["excluded_by_fixed_scratch"] += group in fixed
        row["excluded_by_true_scratch_dependencies"] += group in true
        if not shifted:
            metadata = {(sched.ssa[i].get("source_info") or {}).get("round") for i in ids}
            if len(metadata) == 1:
                row[f"round_{metadata.pop()}"] += 1
    return dict(
        sha256=instruction_digest(code), physical_operations=len(ops), reaching_groups=len(groups), owners=counts
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("kernel", type=Path)
    p.add_argument("schedule", type=Path)
    a = p.parse_args()
    print(json.dumps(audit(read_json(a.kernel), read_json(a.schedule)), indent=2))


if __name__ == "__main__":
    main()
