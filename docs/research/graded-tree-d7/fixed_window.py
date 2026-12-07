"""Verify a two-sided mandatory issue-window bound on a fixed physical tape."""

import argparse
import json
from pathlib import Path

from full import physical
from scripts.kernel_lift import asap, condense, heights
from scripts.research.retiming_windows import mandatory_window_floor, verify_mandatory_window_proof
from scripts.reschedule_kernel import capacity_window_floor


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    tape = json.loads(args.tape.read_bytes())
    graph, _ = physical(dict(instrs=tape, forest_height=10, batch_size=256, rounds=16, values_only=True, seed=123))
    grouped = condense(graph)
    heads, tails = asap(graph, grouped), heights(graph, grouped)
    one_side = capacity_window_floor(graph, heads, tails, set())
    lower = max(one_side["bound"], max(a + b for a, b in zip(heads, tails, strict=True)))
    proof = mandatory_window_floor(
        graph, grouped, heads, tails, set(), set(), lower=lower, horizon=len(tape) - 1, propagate=True
    )
    if proof is None:
        raise SystemExit("No additional two-sided mandatory-window floor")
    verify_mandatory_window_proof(graph, proof)
    print({k: v for k, v in proof.items() if k not in ("operations", "propagation")})
    with args.out.open("x") as out:
        json.dump(proof, out, separators=(",", ":"))
