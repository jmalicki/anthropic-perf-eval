"""Price physical native packet routes, including their setup and raw-tree continuation."""

import argparse
from collections import Counter
import json
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.verify_address_execution_contracts import PLAN
from solver.count_bounds.providers import Port, Work
from solver.count_bounds.record_layouts import LayoutCandidate, build_problem, choose
from solver.count_bounds.replay import simulate_samples
from solver.emission_plan import expand_plan


def recipes(depth, batch):
    """Ordinary record order, with an optional rightmost anchor or four child pointers."""
    for name, count in (("packed", 0), ("single", 1), ("direct", 4), ("one-bank", 4), ("bank", 4)):
        width = 3 + count
        offset = width << depth
        end = offset + (3 << (depth + 2))
        if end > 2 * batch:
            continue
        source = {"depth": depth, "offset": 0, "fields": [0, 1, 2]}
        if offset + 8 - width > batch:
            source["lease_values"] = True
        target = {"depth": depth + 2, "offset": offset, "fields": [0, 1, 2]}
        if end + 5 > batch:
            target["lease_values"] = True
        if end + 5 > 2 * batch:
            target["lookbehind"] = True
        if count:
            target["lookup"] = "anchor"
            source["anchor"] = {"field": 3, "target_depth": depth + 2, "per_descendant": count == 4}
        yield name, (source, target)


def base_options(depth, batch, rounds):
    groups = batch // 8
    if depth < 3 or depth + 5 > 10 or rounds < depth + 6 or not batch or batch % 8:
        raise ValueError("the benchmark study needs vector groups and both packet visits followed by two raw visits")
    plan = json.loads(PLAN.read_bytes())
    options = plan["build_options"] | {
        "forest_height": 10,
        "batch_size": batch,
        "rounds": rounds,
        "execution_contract": "graded",
        "raw_root_groups": groups,
        "packet_groups": 0,
        "shallow_packet_groups": None,
        "packet_levels": 2,
        "packet_third_level_groups": None,
        "packet_grandchild_bank_limit": None,
        "packet_address_flow_bias": False,
        "deep_pointer_mode": "window-flow",
        "deep_pointer_prefix": [groups if r == depth + 4 else 0 for r in range(rounds)],
        "packet_address_reuse_prefix": [groups if r == depth + 4 else 0 for r in range(rounds)],
    }
    if (batch, rounds) == (256, 16):
        options["emission_plan"] = expand_plan(plan, 16, 32, 10)
    else:
        options.update(pack_xor_prefix=None, two_bit_path_prefix=None)
    return options


def run(directory, depth, batch, rounds, *, store_fanout_first=False):
    directory.mkdir(exist_ok=True, parents=True)
    options = base_options(depth, batch, rounds) | {"greedy_store_fanout_first": store_fanout_first}
    ports = (Port("observed-frame", "original-tree-and-output-values"),)
    candidates, report = [], {}
    for name, records in recipes(depth, batch):
        bank_requested = name in ("one-bank", "bank")
        transforms = [t for t in options["transform"] if bank_requested or t != "packet-grandchild-bank"]
        path = directory / (name + ".ssa.json")
        from scheduler_rs import ScratchBudgetExceeded

        try:
            tape, stats = build_kernel_with_args(
                **(
                    options
                    | {
                        "packet_records": list(records),
                        "transform": transforms,
                        "packet_grandchild_bank_limit": 1 if name == "one-bank" else None,
                    }
                ),
                output_json=str(path.resolve()),
                verbose=False,
            )
        except ScratchBudgetExceeded as error:
            report[name] = {"status": "scratch budget exceeded", "reason": str(error)}
            continue
        if stats["budget_exceeded"]:
            raise ValueError(f"{name} exceeded the scratch budget")
        graph = json.loads(path.read_bytes())
        counts = Counter(o["engine"] for o in graph["ops"])
        # Each setup VSTORE has an observable effect and stays on the STORE engine.
        # Attribute exactly these common operations to physical layout activation.
        # All other actual setup and routing costs remain in the complete recipe.
        setup = Work(
            store=sum(
                o["opcode"] == "vstore" and (o.get("source_info") or {}).get("phase") == "load_data"
                for o in graph["ssa_ops"]
            )
        )
        save_kernel_to_json(tape, str(directory / (name + ".kernel.json")), 10, batch, rounds, 123)
        result = simulate_samples(
            {"instrs": tape, "forest_height": 10, "batch_size": batch, "rounds": rounds, "values_only": True}
        )
        applied = dict(stats["transform_sites"]).get("packet-grandchild-bank", 0)
        report[name] = result | {"peak": stats["peak_live"], "slots": counts, "bank_sites": applied}
        if bank_requested and not applied:
            # A zero-match pass leaves a direct route, already represented independently.
            report[name]["status"] = "no bank materialized"
            continue
        print(name, result["cycles"], stats["peak_live"], applied, flush=True)
        candidates.append(LayoutCandidate(name, records, ports, Work(**counts), setup))
    if not candidates or candidates[0].name != "packed":
        raise ValueError("no complete record pair fits this shape")
    report["stage1"] = choose(build_problem(candidates[0], candidates[1:]))
    (directory / "summary.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--depth", type=int, required=True)
    parser.add_argument("--batch", type=int, default=256)
    parser.add_argument("--rounds", type=int, default=16)
    parser.add_argument("--store-fanout-first", action="store_true")
    args = parser.parse_args()
    print(
        json.dumps(
            run(args.out, args.depth, args.batch, args.rounds, store_fanout_first=args.store_fanout_first), indent=2
        )
    )
