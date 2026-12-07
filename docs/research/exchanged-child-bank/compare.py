"""Compare original and exchanged packet-bank homes using normal compiler entry points."""

import argparse
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.emission_encoded_gather_choices import unplaced_graph
from solver.count_bounds.replay import simulate_samples
from solver.emission_plan import expand_plan
from verification.kernel_dataflow import check


def configuration(source, mode, exchanged):
    if source == "reduced":
        options = dict(
            forest_height=7,
            batch_size=256,
            use_greedy=True,
            index_form="mirrored",
            select_bit_source="path",
            values_only=True,
            packet_groups=4,
            packet_levels=3,
            transform=["pack-xor", "packet-grandchild-bank"],
            packet_grandchild_shared_sink=True,
            packet_child_shared_bank_sites=[[6, 1], [6, 2]],
        )
        options["rounds"] = 8
    else:
        plan = json.loads(Path(f"docs/studies/stage1-graded-{source}-plan.json").read_text())
        options = deepcopy(plan["build_options"])
        options["address_forms"] = {f"r3.g{i}": c for i, c in enumerate(plan["incumbent"]["address_encoding"])}
        options.update(rounds=16, forest_height=10, batch_size=256, emission_plan=expand_plan(plan, 16, 32, 10))
    sites = options["packet_child_shared_bank_sites"]
    options["packet_child_dedicated_bank"] = mode == "private"
    options["packet_child_exchanged_bank_sites"] = sites if mode == "exchange" else exchanged
    return options


def census(options, output):
    ops = unplaced_graph(options, output)["ssa_ops"]
    by_id = {op["id"]: op for op in ops}
    memory = Counter()
    cross = Counter()
    for op in ops:
        for edge in op.get("mem_deps", []):
            memory[edge["kind"]] += 1
            producer = by_id[edge["source"]]
            if (producer.get("region") or {}).get("round") == 6 and (op.get("region") or {}).get("round") == 7:
                cross[edge["kind"]] += 1
    return {
        "operations": len(ops),
        "opcodes": dict(Counter(f"{op['engine']}/{op['opcode']}" for op in ops)),
        "memory_dependencies": dict(memory),
        "child_to_descendant": dict(cross),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=("reduced", "888", "889"))
    parser.add_argument("mode", choices=("shared", "private", "exchange"))
    parser.add_argument("out", type=Path)
    parser.add_argument("--exchange-group", type=int, action="append", default=[])
    parser.add_argument("--unplaced-only", action="store_true", help="Export only the paid unplaced source")
    args = parser.parse_args()
    options = configuration(args.source, args.mode, [[6, g] for g in args.exchange_group])
    args.out.mkdir()
    source = census(options, args.out / "unplaced.json")
    if args.unplaced_only:
        print(json.dumps(source))
        return

    import scheduler_rs

    ssa = args.out / "result.ssa.json"
    try:
        tape, stats = build_kernel_with_args(**options, output_json=str(ssa), verbose=False)
    except (scheduler_rs.ScratchBudgetExceeded, RuntimeError, ValueError) as exc:
        if "scratch window" not in str(exc) and "scratch budget" not in str(exc).lower():
            raise
        row = {"allocation_failure": str(exc)}
    else:
        kernel = args.out / "result.kernel.json"
        save_kernel_to_json(
            tape, str(kernel), options["forest_height"], options["batch_size"], options["rounds"], 123, values_only=True
        )
        record = json.loads(kernel.read_bytes())
        proof = check(record, json.loads(ssa.read_bytes()))
        if not proof.ok:
            raise ValueError(proof.findings[:3])
        samples = simulate_samples(record)
        issues = sum((Counter({e: len(ops) for e, ops in tick.items()}) for tick in tape), Counter())
        row = {
            "cycles": samples["cycles"],
            "peak_live": stats["peak_live"],
            "issues": dict(issues),
            "lanes": issues["alu"] + 8 * issues["valu"],
            "sha256": sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest(),
        }
    row["source"] = source
    (args.out / "receipt.json").write_text(json.dumps(row, indent=2) + "\n")
    print(json.dumps(row))


if __name__ == "__main__":
    main()
