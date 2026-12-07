"""Verify fixed-scratch and native physical evidence for the combined mux rewrite."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from scripts.memory_contract_report import report
from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape
from scripts.research.retiming_windows import verify_mandatory_window_proof
from solver.count_bounds.replay import simulate_samples
from verification.kernel_dataflow import check, format_report
from verification.memory_alias import load_kernel


def tape_key(code):
    return sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path, help="greedy kernel.json")
    parser.add_argument("retiming", type=Path, help="fixed retiming CP-SAT report")
    parser.add_argument("retimed", type=Path, help="fixed retiming kernel.json")
    parser.add_argument("native", type=Path, help="native assignment replay directory")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    code, layout = load_kernel(str(args.original))
    retimed, _ = load_kernel(str(args.retimed))
    if retimed != code:
        raise ValueError("retimed tape differs from the independently replayed original")
    outcome = json.loads(args.retiming.read_bytes())["cpsat"]
    proof = outcome["mandatory_window_floor"]
    graph = lift_tape(code, [layout, ExtendedHeader(layout.forest_height, layout.batch_size, layout.rounds)])
    if verify_mandatory_window_proof(graph, proof) != len(code):
        raise ValueError("fixed tape floor does not close")
    kernel = json.loads((args.native / "kernel.json").read_bytes())
    ssa = json.loads((args.native / "ssa.json").read_bytes())
    dataflow = check(kernel, ssa)
    if not dataflow.ok:
        raise ValueError(format_report(dataflow))
    for path in (args.original, args.native / "kernel.json"):
        frame = report(path, layouts="all")
        if not frame["ok"]:
            raise ValueError(str(frame["violations"]))
    physical = simulate_samples(kernel, seeds=(123, 9241))
    fixed = simulate_samples(json.loads(args.original.read_bytes()), seeds=(123, 9241))

    def inventory(tape):
        return Counter((engine, op[0]) for bundle in tape for engine, ops in bundle.items() for op in ops)

    a, b = inventory(code), inventory(kernel["instrs"])
    data = {
        "fixed": {
            "cycles": len(code),
            "instruction_sha256": tape_key(code),
            "window": {k: v for k, v in proof.items() if k != "operations"},
            "branches": outcome["branches"],
            "deterministic_budget": outcome["deterministic_time_budget"],
            "deterministic_time": outcome["deterministic_time"],
            "samples": fixed["samples"],
        },
        "native": {
            "cycles": physical["cycles"],
            "samples": physical["samples"],
            "instruction_sha256": tape_key(kernel["instrs"]),
            "peak_live": ssa["peak_live_words"],
            "max_addr": ssa["max_addr"],
            "issue_counts": dict(
                sorted(
                    Counter(
                        engine for bundle in kernel["instrs"] for engine, ops in bundle.items() for _ in ops
                    ).items()
                )
            ),
            "replaced_opcodes": [[e, o, n] for (e, o), n in sorted((a - b).items())],
            "added_opcodes": [[e, o, n] for (e, o), n in sorted((b - a).items())],
        },
    }
    args.output.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
