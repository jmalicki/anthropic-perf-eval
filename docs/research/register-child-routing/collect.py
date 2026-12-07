"""Collect compiler receipts and independently check fixed-retiming capacity proofs."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from scripts.reschedule_kernel import asap, condense, heights
from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape
from scripts.research.retiming_windows import verify_mandatory_window_proof
from solver.count_bounds.replay import simulate_samples
from verification.memory_alias import load_kernel


def row(directory):
    result = json.loads((directory / "receipt.json").read_bytes())
    code, layout = load_kernel(str(directory / "kernel.json"))
    digest = sha256(json.dumps(code, separators=(",", ":"), sort_keys=True).encode()).hexdigest()
    if (
        digest != result["tape_sha256"]
        or sha256((directory / "ssa.json").read_bytes()).hexdigest() != result["ssa_sha256"]
    ):
        raise ValueError("receipt identifies a different compiler program")
    issues = Counter(engine for b in code for engine, slots in b.items() for _ in slots)
    if (
        issues != result["issued"]
        or len(code) != result["cycles"]
        or result["arithmetic"] != issues["alu"] + 8 * issues["valu"]
    ):
        raise ValueError("compiler inventory differs from the physical tape")
    fixed = directory / "retimed.json"
    if fixed.exists():
        solve = json.loads(fixed.read_bytes())["cpsat"]
        proof = solve["mandatory_window_floor"]
        graph = lift_tape(code, [layout, ExtendedHeader(layout.forest_height, layout.batch_size, layout.rounds)])
        if proof is None:
            components = condense(graph)
            head = asap(graph, components)
            tail = heights(graph, components)
            verified = max(a + b for a, b in zip(head, tail, strict=True))
            if verified != solve["critical_path"] or verified != solve["bound"]:
                raise ValueError("reported bound needs a certificate beyond the critical path")
            certificate = {"critical_path": verified}
        else:
            verified = verify_mandatory_window_proof(graph, proof)
            certificate = {"window": {k: v for k, v in proof.items() if k != "operations"}}
        retimed, _ = load_kernel(str(directory / "retimed.kernel.json"))
        if retimed != code:
            kernel = json.loads((directory / "kernel.json").read_bytes())
            kernel["instrs"] = retimed
            samples = simulate_samples(kernel, seeds=(123, 9241))["samples"]
            if samples != result["samples"]:
                raise ValueError("retimed program has different physical replay results")
            certificate["retimed_samples"] = samples
        if verified != solve["bound"] or len(retimed) != solve["objective"]:
            raise ValueError("interval or incumbent differs from the replayed compiler tape")
        result["fixed_retiming"] = {
            k: solve[k]
            for k in ("status", "objective", "bound", "deterministic_time_budget", "deterministic_time", "branches")
        }
        result["fixed_retiming"].update(certificate)
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--case", nargs=2, action="append", required=True, metavar=("NAME", "DIRECTORY"))
    args = p.parse_args()
    args.out.write_text(json.dumps({name: row(Path(path)) for name, path in args.case}, indent=2) + "\n")
