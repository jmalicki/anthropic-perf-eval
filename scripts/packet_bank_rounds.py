"""Extract exact packet issue cycles by group from the pinned reference and local captures."""

import argparse
import ast
from collections import defaultdict
from itertools import product
import json
from pathlib import Path

from scripts.attribute_kernel_gap import local_rows, lowered_source, machine_slots, reference_rows


def reference_trace(source, kernel):
    reference_rows(source, machine_slots(kernel))
    module = ast.parse(source.read_bytes())
    plan = next(
        ast.literal_eval(node.value)
        for node in module.body
        if isinstance(node, ast.Assign) and node.targets[0].id == "_ISSUE_PLAN"
    )

    def rows(family):
        axes, issues = plan[family]
        return [
            (*coordinates, cycle)
            for coordinates, cycle in zip(product(*axes), issues, strict=True)
            if cycle is not None
        ]

    groups = {group: defaultdict(list) for group in range(32)}
    families = (
        ("packet", ("round", "group", "lane")),
        ("packet_2", ("group", "lane")),
        ("packet_3", ("round", "group", "lane", "word")),
        ("packet_6", ("group", "lane", "word")),
        ("packet_7", ("group", "lane")),
        ("packet_8", ("group", "lane")),
        ("packet_select", ("group",)),
        ("middle_node", ("group",)),
        ("middle_bank_node", ("group",)),
        ("leaf_node", ("group",)),
        ("deep_packet", ("round", "group", "lane")),
        ("cache_bit", ("round", "group")),
        ("cache_bit_2", ("round", "group", "lane")),
        ("branch_bit", ("round", "group")),
        ("branch_bit_2", ("round", "group", "lane")),
        ("branch_bit_3", ("round", "group")),
    )
    for family, fields in families:
        for *coordinates, cycle in rows(family):
            row = dict(zip(fields, coordinates, strict=True))
            group = row.pop("group")
            groups[group][family].append({**row, "cycle": cycle})

    for group, trace in groups.items():
        indexes = {
            family: {(op.get("round"), op["lane"], op.get("word")): op["cycle"] for op in trace[family]}
            for family in ("packet_3", "packet_6", "packet_7", "packet_8")
        }
        (reload,) = (op["cycle"] for op in trace["leaf_node"])
        first = min(indexes["packet_3"][5, lane, 4] for lane in range(8))
        if group >= 4 and first <= groups[group - 4]["leaf_node"][0]["cycle"]:
            raise ValueError(f"reference overwrites a previous leaf bank before reload at group {group}")
        for lane in range(8):
            steps = [
                indexes["packet_3"][5, lane, 4],
                indexes["packet_6"][None, lane, 6],
                indexes["packet_7"][None, lane, None],
                indexes["packet_8"][None, lane, None],
                reload,
            ]
            if not all(a < b for a, b in zip(steps, steps[1:])):
                raise ValueError(f"reference leaf writes are unordered at group {group} lane {lane}")
    return groups


def local_trace(schedule, kernel):
    local_rows(schedule, kernel)
    definitions = {op["id"]: op for op in schedule["ssa_ops"]}
    grouped = defaultdict(lambda: defaultdict(list))
    for op in schedule["ops"]:
        src = lowered_source(op, definitions)["source_info"]
        phase = src["phase"]
        if phase not in {"tree_access", "xor", "branch"} or src["round"] is None:
            continue
        grouped[src["round"]][str(src["group"])].append(
            {"cycle": op["cycle"], "phase": phase, "engine": op["engine"], "slot": op["slot"]}
        )
    return grouped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference-source", type=Path, required=True)
    parser.add_argument("--reference-kernel", type=Path, required=True)
    parser.add_argument("--ours", nargs=3, metavar=("LABEL", "SCHEDULER", "KERNEL"), action="append", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    load = lambda path: json.loads(Path(path).read_text())
    report = {"reference": reference_trace(args.reference_source, load(args.reference_kernel))}
    for label, schedule, kernel in args.ours:
        if label in report:
            parser.error(f"--ours label {label!r} is reserved or repeated")
        report[label] = local_trace(load(schedule), load(kernel))
    args.out.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
