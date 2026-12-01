"""Compare a verified 861 proof against the static two-bundle family boundaries."""

import argparse
import json
from pathlib import Path

from solver.finite_jump_domains import frozen_header, verify


def check(kernel, proof):
    code = kernel["instrs"]
    verified = verify(code, proof, header=frozen_header(kernel))
    if (
        verified["instruction_sha256"]
        != "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4"
    ):
        raise ValueError("expected the pinned public 861 program")
    # Stage starts reverse indexed by their second word's exit in the published
    # static inventory. The domain analysis never consults this information.
    exits = [
        ("jump_indirect", r)
        for r in (802, 801, 804, 799, 803, 805, 806, 1, 3, 2, 5, 0, 4, 6, 7)
    ]
    exits.append(("jump", 61848))
    by_exit = {end: set() for end in exits}
    for pc, bundle in enumerate(code):
        for slot in bundle.get("flow", []):
            if tuple(slot) in by_exit:
                by_exit[tuple(slot)].add(pc - 1)
    events = verified["indirect"]
    if len(events) != len(exits):
        raise ValueError("wrong number of indirect jumps")
    for stage, (event, end) in enumerate(zip(events, exits)):
        family = by_exit[end]
        if len(family) != 64 or family != set(event["targets"]):
            raise ValueError(f"mismatched static addresses at stage {stage}")
    return {
        "families_matched": len(events),
        "addresses_per_family": 64,
        "counted_cycles": [verified["lower_cycles"], verified["upper_cycles"]],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("proof", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            check(
                json.loads(args.kernel.read_text()), json.loads(args.proof.read_text())
            )
        )
    )
