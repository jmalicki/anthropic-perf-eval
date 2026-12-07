"""Run the #828 continuation checker on three polynomial tapes."""

import argparse
from hashlib import sha256
import importlib.util
import json
from pathlib import Path

from scripts.research.constant_issue_repair import instruction_digest


ARMS = [
    ("g0-g1-degree2-early", 2, 891, "0203262d9305f9a1057f17db5a1d0e09f10efd9b8b8cab451090996d1ebcc278"),
    ("g0-g2-degree3-early", 3, 895, "ec3c66309ed353556807890ce8b50323d355a8e43fa834dfec04467c994d5147"),
    ("g28-g31-degree2-early", 4, 896, "1b22bb10ad2c54b2a6f2ff795ffacfa911feeca005678a0f40f4613097f812ad"),
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checker", type=Path, required=True)
    parser.add_argument("--tapes", type=Path, required=True)
    args = parser.parse_args()
    spec = importlib.util.spec_from_file_location("continuation_capacity", args.checker)
    if spec is None or spec.loader is None:
        parser.error(f"cannot load checker at {args.checker}")
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    results = []
    for name, groups, cycles, expected in ARMS:
        tape = checker.read_tape(args.tapes / (name + ".json.gz"))
        if len(tape) != cycles or instruction_digest(tape) != expected:
            raise ValueError(f"unexpected instruction tape: {name}")
        gathered = checker.NATIVE_GATHER_LOADS - 8 * groups
        results.append(
            {
                "arm": name,
                "cycles": cycles,
                "instruction_sha256": expected,
                "expected_gathers": gathered,
                "traces": checker.native_traces(tape, expected_gathers=gathered),
            }
        )
    print(json.dumps({"checker_sha256": sha256(args.checker.read_bytes()).hexdigest(), "results": results}, indent=2))


if __name__ == "__main__":
    main()
