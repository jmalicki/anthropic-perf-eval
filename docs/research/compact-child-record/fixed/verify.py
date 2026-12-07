"""Check the fixed compact-child-record schedule and its 884-cycle exclusion."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from scripts.kernel_lift import CAP, asap, check_schedule, condense, heights
from scripts.memory_contract_report import report
from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape
from verification.memory_alias import load_kernel

TAPE_SHA256 = "cb397d1f149313ec4d13ac9afc0515e680edbe91f8919c035963e5a8f04a56b9"


def verify(path):
    digest = sha256(path.read_bytes()).hexdigest()
    if digest != TAPE_SHA256:
        raise ValueError(f"expected the paid compact-child tape, got {digest}")
    bundles, layout = load_kernel(path)
    extended = ExtendedHeader(layout.forest_height, layout.batch_size, layout.rounds)
    graph = lift_tape(bundles, [layout, extended])
    cycles = [op.cycle for op in graph.ops]
    if check_schedule(graph, cycles) or max(cycles) + 1 != 885:
        raise ValueError("original fixed schedule failed verification")

    groups = condense(graph)
    heads, tails = asap(graph, groups), heights(graph, groups)
    cutoff, first, last = 884, 122, 709
    mandatory = sum(
        op.engine == "valu" and head >= first and cutoff - tail <= last
        for op, head, tail in zip(graph.ops, heads, tails, strict=True)
    )
    slots = (last - first + 1) * CAP["valu"]
    if mandatory != 3529 or slots != 3528:
        raise ValueError(f"unexpected VALU certificate: {mandatory} issues, {slots} slots")

    memory = report(path, layouts="all")
    if not memory["ok"] or "frame-preserving" not in memory["satisfies"]:
        raise ValueError(f"dual-ABI output or frame check failed: {memory['violations']}")
    return {
        "source_sha256": digest,
        "issues": len(graph.ops),
        "edges": len(graph.edges),
        "optimum": 885,
        "excluded_cutoff": cutoff,
        "engine": "valu",
        "first_tick": first,
        "last_tick": last,
        "mandatory_issues": mandatory,
        "available_slots": slots,
        "memory_contracts_passed": memory["satisfies"],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.kernel), indent=2))
