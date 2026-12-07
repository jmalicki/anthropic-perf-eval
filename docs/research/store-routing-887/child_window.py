"""Verify the STORE overload and identify the compiler groups whose writes occupy it."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from observers import Physical, classify, require
from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape
from scripts.research.retiming_windows import verify_mandatory_window_proof
from verification.memory_alias import load_kernel


def assess(directory, result, propagated):
    code, layout = load_kernel(str(directory / "kernel.json"))
    graph = lift_tape(code, [layout, ExtendedHeader(layout.forest_height, layout.batch_size, layout.rounds)])
    proof = json.loads(result.read_bytes())["cpsat"]["mandatory_window_floor"]
    verify_mandatory_window_proof(graph, proof)
    require(proof["engine"] == "store", "expected a STORE bottleneck")
    physical = Physical(json.loads((directory / "ssa.json").read_bytes()), code)
    _, stores = classify(physical)
    inverse = {ref: i for i, ref in physical.refs.items()}
    store_slot = {(r[0], tuple(physical.slot(r))): r for r in inverse if r[1] == "store"}
    counts = Counter()
    by_group = defaultdict(Counter)
    for member in proof["operations"]:
        op = graph.ops[member["index"]]
        ref = store_slot[op.cycle, tuple(op.slot)]
        if ref in stores:
            label = f"R{stores[ref]}"
            group = physical.ssa[inverse[ref]]["source_info"]["group"]
            if group is not None:
                by_group[label][group] += 1
        else:
            require(op.slot[0] == "vstore", "unrecognized scalar STORE")
            label = "vector setup or output"
        counts[label] += 1
    require(sum(counts.values()) == proof["required_issues"], "inconsistent window size")
    tail = proof["target"] - proof["last_tick"]
    capacity = 2 * (860 - tail - proof["first_tick"] + 1)
    stronger = json.loads(propagated.read_bytes())["cpsat"]["mandatory_window_floor"]
    bound = verify_mandatory_window_proof(graph, stronger)
    require(bound == stronger["bound"] and stronger.get("propagation"), "missing propagated proof")
    final_members = []
    for member in stronger["operations"]:
        op = graph.ops[member["index"]]
        final_members.append(dict(engine=op.engine, opcode=op.slot[0], original_tick=op.cycle))
    return dict(
        propagated_proof={k: v for k, v in stronger.items() if k not in ("operations", "propagation")},
        propagation_rounds=len(stronger["propagation"]),
        final_members=final_members,
        proof={k: v for k, v in proof.items() if k != "operations"},
        roles=counts,
        groups_with_source_labels=by_group,
        capacity_at_860_if_windows_held=capacity,
        excess_at_860_if_windows_held=sum(counts.values()) - capacity,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("directory", "fixed_result", "propagated_result", "output"):
        p.add_argument(name, type=Path)
    args = p.parse_args()
    args.output.write_text(
        json.dumps(assess(args.directory, args.fixed_result, args.propagated_result), indent=2) + "\n"
    )
